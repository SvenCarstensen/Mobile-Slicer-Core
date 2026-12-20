#include "BambuBridge.h"
#include "libslic3r_version.h"
#include "MeshLimits.hpp"
#include "LayerEvents.hpp"
#include "ModelEditing.hpp"
#include "generated/BambuFilamentIds.hpp"
#include "libslic3r/pchheader.hpp"
#include "libslic3r/Model.hpp"
#include "libslic3r/Print.hpp"
#include "libslic3r/PrintConfig.hpp"
#include "libslic3r/Utils.hpp"
#include "libslic3r/Format/bbs_3mf.hpp"
#include "libslic3r/GCode/WipeTowerEstimate.hpp"
#include "libslic3r/ClipperUtils.hpp"
#include "libslic3r/Geometry/ConvexHull.hpp"
#include <boost/nowide/cstdlib.hpp>
#include <nlohmann/json.hpp>
#include <tbb/global_control.h>
#include <tbb/task_arena.h>
#include <atomic>
#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <filesystem>
#include <mutex>

using namespace Slic3r;
extern std::mutex bs_engine_mutex;
extern void bs_init_printer_config(DynamicPrintConfig&);
extern void bs_apply_layer_ranges(ModelObject&,const nlohmann::json&);
extern void bs_apply_layer_profile(ModelObject&,const nlohmann::json&);
struct BSJob {
    std::atomic<float> progress{0};
    std::atomic<bool> cancelled{false};
    Print print;
    std::string result, error;
};
const char* bs_engine_version() {
    return "OrcaSlicer " SoftFever_VERSION " (" ORCA_REVISION ") · Mobile Slicer " MOBILE_SLICER_VERSION;
}
BSJob* bs_job_create() { try { return new BSJob; } catch (...) { return nullptr; } }
float bs_job_progress(const BSJob* j) { return j ? j->progress.load() : 0; }
void bs_job_cancel(BSJob* j) { if (j) { j->cancelled = true; j->print.cancel(); } }
const char* bs_job_result(const BSJob* j) { return j ? j->result.c_str() : ""; }
const char* bs_job_error(const BSJob* j) { return j ? j->error.c_str() : "Could not allocate slicing job"; }
void bs_job_destroy(BSJob* j) { delete j; }

// Places the prime tower safely inside the printable area and clear of models
// when the user has not pinned wipe_tower_x / wipe_tower_y explicitly.
static void bs_auto_place_prime_tower(const Model& model, DynamicPrintConfig& config, double layer_height) {
    if (!config.opt_bool("enable_prime_tower")) return;
    const auto* area = config.option<ConfigOptionPoints>("printable_area");
    if (!area || area->values.size() < 3) return;

    std::vector<unsigned int> slots;
    double max_height = 0.0;
    Polygons obstacles;
    for (const auto* object : model.objects) {
        const auto mesh = object->mesh();
        if (mesh.empty()) continue;
        const auto box = mesh.bounding_box();
        max_height = std::max(max_height, box.max.z());
        Points pts;
        pts.reserve(mesh.its.vertices.size());
        for (const auto& v : mesh.its.vertices)
            pts.emplace_back(scaled<coord_t>(v.x()), scaled<coord_t>(v.y()));
        if (pts.size() >= 3) {
            auto hull = Geometry::convex_hull(std::move(pts));
            for (auto& expanded : offset(hull, float(scaled<double>(5.0))))
                obstacles.push_back(std::move(expanded));
        }
        const int obj_ext = object->config.has("extruder") ? object->config.opt_int("extruder") : 1;
        for (const auto* vol : object->volumes) {
            if (!vol->is_model_part()) continue;
            int ext = vol->config.has("extruder") ? vol->config.opt_int("extruder") : obj_ext;
            if (ext <= 0) ext = obj_ext > 0 ? obj_ext : 1;
            const unsigned int slot = static_cast<unsigned int>(std::max(0, ext - 1));
            if (std::find(slots.begin(), slots.end(), slot) == slots.end())
                slots.push_back(slot);
        }
    }
    if (slots.size() < 2 || max_height <= 0.0) return;
    std::sort(slots.begin(), slots.end());

    const auto tower_type = resolve_wipe_tower_type(config);
    const auto fp = estimate_wipe_tower_footprint(config, tower_type, slots, layer_height, max_height);
    if (fp.width <= 0.0 || fp.depth <= 0.0) return;

    Polygon outline = estimate_wipe_tower_first_layer_outline(config, tower_type, fp.width, fp.depth, fp.height);
    if (outline.empty()) {
        outline = Polygon({
            Point(0, 0),
            Point(scaled<coord_t>(fp.width), 0),
            Point(scaled<coord_t>(fp.width), scaled<coord_t>(fp.depth)),
            Point(0, scaled<coord_t>(fp.depth)),
        });
    }
    if (const auto* rot = config.option<ConfigOptionFloat>("wipe_tower_rotation_angle"); rot && rot->value != 0.0)
        outline.rotate(Geometry::deg2rad(rot->value));

    const double brim = std::max(0.0, fp.brim_width);
    Polygon footprint = outline;
    if (brim > 0.0) {
        auto grown = offset(outline, float(scaled<double>(brim + 1.0)));
        if (!grown.empty()) footprint = grown.front();
    }
    const BoundingBox fbox = get_extents(footprint);

    double bed_min_x = 1e9, bed_min_y = 1e9, bed_max_x = -1e9, bed_max_y = -1e9;
    for (const auto& p : area->values) {
        bed_min_x = std::min(bed_min_x, p.x());
        bed_min_y = std::min(bed_min_y, p.y());
        bed_max_x = std::max(bed_max_x, p.x());
        bed_max_y = std::max(bed_max_y, p.y());
    }
    if (const auto* excl = config.option<ConfigOptionPoints>("bed_exclude_area"); excl && excl->values.size() >= 3) {
        Points epts;
        for (const auto& p : excl->values)
            epts.emplace_back(scaled<coord_t>(p.x()), scaled<coord_t>(p.y()));
        obstacles.push_back(Geometry::convex_hull(std::move(epts)));
    }

    constexpr double pad = 4.0;
    double x_lo = bed_min_x + pad - unscaled<double>(fbox.min.x());
    double x_hi = bed_max_x - pad - unscaled<double>(fbox.max.x());
    double y_lo = bed_min_y + pad - unscaled<double>(fbox.min.y());
    double y_hi = bed_max_y - pad - unscaled<double>(fbox.max.y());
    if (x_lo > x_hi) { const double mid = (bed_min_x + bed_max_x) * 0.5 - unscaled<double>(fbox.center().x()); x_lo = x_hi = mid; }
    if (y_lo > y_hi) { const double mid = (bed_min_y + bed_max_y) * 0.5 - unscaled<double>(fbox.center().y()); y_lo = y_hi = mid; }

    const BoundingBox anchor_bounds(
        Point(scaled<coord_t>(x_lo), scaled<coord_t>(y_lo)),
        Point(scaled<coord_t>(x_hi), scaled<coord_t>(y_hi))
    );
    const Point target(scaled<coord_t>(x_lo), scaled<coord_t>(y_hi));
    auto placed = nearest_clear_wipe_tower_anchor(anchor_bounds, footprint, obstacles, target);
    const double final_x = placed ? unscaled<double>(placed->x()) : x_lo;
    const double final_y = placed ? unscaled<double>(placed->y()) : y_hi;
    config.set_key_value("wipe_tower_x", new ConfigOptionFloats({final_x}));
    config.set_key_value("wipe_tower_y", new ConfigOptionFloats({final_y}));
}

int bs_job_run(BSJob* job, const float* triangles, size_t triangle_count,
               const char* profile_path, const char* options_json, const char* output_path) {
    if (!job) return 1;
    std::string temporary;
    try {
        if (!triangles || triangle_count == 0 || !profile_path || !output_path)
            throw std::runtime_error("Invalid model or output path");
        if (triangle_count > bs_mesh_limits::max_triangles)
            throw std::runtime_error(bs_mesh_limits::project_limit_error);
        if (job->cancelled) throw CanceledException();
        // Avoid unbounded worker pools and simultaneous engine global-state mutations.
        std::unique_lock<std::mutex> engine_lock(bs_engine_mutex);
        if (job->cancelled) throw CanceledException();
        tbb::global_control threads(tbb::global_control::max_allowed_parallelism, 4);
        set_logging_level(1);
        const char* tmpdir = boost::nowide::getenv("TMPDIR");
        set_temporary_dir((tmpdir && *tmpdir) ? std::string(tmpdir) : std::filesystem::temp_directory_path().u8string());
        const auto options = nlohmann::json::parse(options_json ? options_json : "{}");
        Model model;
        auto parts=options.value("objects", nlohmann::json::array({{{"start",0},{"count",triangle_count},{"name","iPad model"},{"filament",1}}}));
        if(parts.empty()) throw std::runtime_error("No printable objects");
        std::map<std::string,ModelObject*> roots;
        size_t remaining_triangles = bs_mesh_limits::max_triangles;
        for(int pass=0;pass<2;++pass) for(const auto& part:parts) {
            if(part.contains("parentId") != bool(pass))continue;
            size_t start=part.at("start"), count=part.at("count");
            if(count==0 || start>triangle_count || count>triangle_count-start) throw std::runtime_error("Invalid object range");
            if (count > remaining_triangles)
                throw std::runtime_error(bs_mesh_limits::project_limit_error);
            remaining_triangles -= count;
            indexed_triangle_set its;
            its.vertices.reserve(count*3); its.indices.reserve(count);
            for(size_t t=0;t<count;++t) {
                for(size_t v=0;v<3;++v) {
                    const float* p=triangles+(start+t)*9+v*3;
                    if(!std::isfinite(p[0])||!std::isfinite(p[1])||!std::isfinite(p[2])) throw std::runtime_error("Invalid model coordinate");
                    its.vertices.emplace_back(p[0],p[1],p[2]);
                }
                its.indices.emplace_back(int(t*3),int(t*3+1),int(t*3+2));
            }
            its_merge_vertices(its);
            bs_add_scene_volume(model,TriangleMesh(std::move(its)),part,roots);
        }

        // apply() creates options through their definitions, retaining enum maps.
        // Cloning FullPrintConfig directly copies enum-vector defaults with null maps.
        DynamicPrintConfig config;
        config.apply(FullPrintConfig::defaults());
        std::map<std::string,std::string> attributes;
        std::string reason;
        ConfigSubstitutionContext substitutions(ForwardCompatibilitySubstitutionRule::EnableSilent);
        if (config.load_from_json(profile_path, substitutions, false, attributes, reason) != 0)
            throw std::runtime_error("Could not load printer profile: " + reason);
        bs_init_printer_config(config);
        const double layer = options.value("layer_height", 0.2);
        const int walls = options.value("walls", 2);
        const int infill = options.value("infill", 15);
        if (!std::isfinite(layer) || layer < 0.01 || layer > 10 || walls < 0 || walls > 100 || infill < 0 || infill > 100)
            throw std::runtime_error("Invalid print settings");
        config.set_deserialize_strict("layer_height", std::to_string(layer));
        // Preserve the nozzle-specific initial layer from the selected profile.
        config.set_deserialize_strict("wall_loops", std::to_string(walls));
        config.set_deserialize_strict("sparse_infill_density", std::to_string(infill) + "%");
        config.set_deserialize_strict("enable_support", options.value("supports", false) ? "1" : "0");
        config.set_deserialize_strict("post_process", "");
        config.set_deserialize_strict("enable_prime_tower", "0");
        config.set_deserialize_strict("filename_format", "plate.gcode");
        if (options.contains("overrides")) {
            for (auto it=options["overrides"].begin();it!=options["overrides"].end();++it) {
                if(it.key()=="post_process") continue;
                config.set_deserialize_strict(it.key(), it.value().get<std::string>());
            }
        }
        config.normalize_fdm();
        // Tablet scenes use a local 0..width/depth bed. Orca machine coordinates
        // may instead be centered on a delta printer or have a negative offset.
        if (options.contains("origin")) {
            const auto origin = options["origin"].get<std::vector<double>>();
            if (origin.size() != 2 || !std::isfinite(origin[0]) || !std::isfinite(origin[1]))
                throw std::runtime_error("Invalid printer origin");
            for (auto* object : model.objects) object->translate(Vec3d(origin[0],origin[1],0));
        }
        const bool user_pinned_tower = options.contains("overrides") &&
            (options["overrides"].contains("wipe_tower_x") || options["overrides"].contains("wipe_tower_y"));
        if (!user_pinned_tower) bs_auto_place_prime_tower(model, config, layer);
        // Same vendor detection as the upstream Orca command-line slicer.
        job->print.is_BBL_printer() = config.opt_string("printer_model").compare(0,9,"Bambu Lab") == 0;
        if (job->print.is_BBL_printer()) {
            if (auto* ids = config.option<ConfigOptionStrings>("filament_ids"))
                for (auto& id : ids->values) id = bs_bambu_filament_id(id);
        }
        const auto layer_events = bs_layer_events::apply(model, config, options, job->print.is_BBL_printer());
        job->print.set_plate_origin(Vec3d::Zero());
        job->print.set_status_callback([job](const PrintBase::SlicingStatus& status) {
            if (job->cancelled) throw CanceledException();
            if (status.percent >= 0) job->progress = std::clamp(status.percent / 100.f, 0.f, 0.98f);
        });
        job->print.apply(model, config);
        if (job->cancelled) throw CanceledException();
        auto problem = job->print.validate();
        if (!problem.string.empty()) throw std::runtime_error(problem.string);
        temporary = std::string(output_path) + ".partial.gcode";
        GCodeProcessorResult result;
        // Upstream's locale-initialization barrier uses the arena's concurrency.
        // Match it to the global cap so it cannot wait for unavailable workers.
        tbb::task_arena arena(4);
        arena.execute([&] {
            job->print.process();
            if (job->cancelled) throw CanceledException();
            if (std::any_of(layer_events.begin(), layer_events.end(), [](const auto& entry) {
                    return entry.second.kind == "filament_change";
                }) && job->print.extruders(false).size() != 1)
                throw std::runtime_error(bs_layer_events::single_filament);
            job->print.export_gcode(temporary, &result);
        });
        bs_layer_events::verify(temporary, layer_events);
        if (job->cancelled) throw CanceledException();
        if (boost::nowide::rename(temporary.c_str(), output_path) != 0)
            throw std::runtime_error("Could not finish the export file");
        if (options.contains("package_path")) {
            PlateData plate;
            plate.plate_index = 0;
            for (size_t i=0;i<model.objects.size();++i) plate.objects_and_instances.emplace_back(int(i),0);
            plate.gcode_file = output_path;
            plate.is_sliced_valid = true;
            plate.printer_model_id = config.opt_string("printer_model");
            plate.nozzle_diameters = config.option("nozzle_diameter")->serialize();
            plate.gcode_prediction = std::to_string(int(result.print_statistics.modes[0].time));
            plate.gcode_weight = std::to_string(job->print.print_statistics().total_weight);
            plate.toolpath_outside = result.toolpath_outside;
            plate.timelapse_warning_code = result.timelapse_warning_code;
            plate.is_label_object_enabled = result.label_object_enabled;
            plate.limit_filament_maps = result.limit_filament_maps;
            plate.layer_filaments = result.layer_filaments;
            plate.filament_change_sequence = result.filament_change_sequence;
            plate.nozzle_change_sequence = result.nozzle_change_sequence;
            plate.optimal_assignment = result.optimal_assignment;
            plate.first_layer_time = std::to_string(result.initial_layer_time);
            plate.is_support_used = job->print.is_support_used();
            plate.config.apply(config);
            plate.parse_filament_info(&result);
            auto package = options["package_path"].get<std::string>();
            auto staging = package + ".partial.3mf";
            StoreParams params;
            params.path = staging.c_str(); params.model = &model; params.config = &config;
            params.plate_data_list = {&plate};
            params.strategy = SaveStrategy::Zip64 | SaveStrategy::WithGcode | SaveStrategy::WithSliceInfo | SaveStrategy::Silence;
            int packageStage=0;
            params.proFn=[&](int stage,int,int,bool& cancel){packageStage=stage;cancel=job->cancelled;};
            try {
                if (!store_bbs_3mf(params)) throw std::runtime_error("Could not create printer package (stage " + std::to_string(packageStage) + ")");
                if (job->cancelled) throw CanceledException();
                if (boost::nowide::rename(staging.c_str(),package.c_str()) != 0) throw std::runtime_error("Could not finish printer package");
            } catch (...) { boost::nowide::remove(staging.c_str()); throw; }
        }
        job->result = nlohmann::json({{"path", output_path}, {"triangles", triangle_count}, {"engine", bs_engine_version()}}).dump();
        job->progress = 1;
        return 0;
    } catch (const CanceledException&) {
        job->error = "Slicing cancelled";
        if (!temporary.empty()) boost::nowide::remove(temporary.c_str());
        return 2;
    } catch (const SlicingErrors& e) {
        job->error = job->print.slicing_errors_message(e);
    } catch (const std::exception& e) {
        job->error = e.what();
    } catch (...) {
        job->error = "Unknown slicing error";
    }
    if (!temporary.empty()) boost::nowide::remove(temporary.c_str());
    return 1;
}
