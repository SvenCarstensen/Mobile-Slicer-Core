#include "BambuBridge.h"
#include "MeshLimits.hpp"
#include "ModelEditing.hpp"
#include "libslic3r/pchheader.hpp"
#include "libslic3r/Model.hpp"
#include "libslic3r/Orient.hpp"
#include "libslic3r/Geometry.hpp"
#include "libslic3r/TriangleMeshSlicer.hpp"
#include "libslic3r/CutUtils.hpp"
#include "libslic3r/MeshBoolean.hpp"
#include "libslic3r/Preset.hpp"
#include "libslic3r/Utils.hpp"
#include "libslic3r/PrintConfig.hpp"
#include "libslic3r/Print.hpp"
#include "libslic3r/Slicing.hpp"
#include "libslic3r/QuadricEdgeCollapse.hpp"
#include "libslic3r/Format/STL.hpp"
#include "libslic3r/Format/svg.hpp"
#include "libslic3r/Format/STEP.hpp"
#include "libslic3r/Format/3mf.hpp"
#include "libslic3r/Format/bbs_3mf.hpp"
#include "libslic3r/GCode/GCodeProcessor.hpp"
#include <boost/nowide/cstdlib.hpp>
#include <boost/nowide/fstream.hpp>
#include <nlohmann/json.hpp>
#include <miniz.h>
#include <numeric>
#include <fstream>
#include <cstdlib>
#include <filesystem>
#include <limits>
#include <mutex>
#include <unordered_set>
#include <tbb/global_control.h>
#include <tbb/task_arena.h>
using namespace Slic3r;
using namespace bs_mesh_limits;
using json = nlohmann::json;
std::mutex bs_engine_mutex;

void bs_apply_layer_ranges(ModelObject& object,const json& ranges) {
    if(!ranges.is_array()||ranges.size()>100)throw std::runtime_error("Invalid layer height ranges.");
    double last=0;
    for(const auto& row:ranges) {
        if(!row.is_array()||row.size()!=3)throw std::runtime_error("Invalid layer height range.");
        double lo=row[0],hi=row[1],height=row[2];
        if(!std::isfinite(lo)||!std::isfinite(hi)||!std::isfinite(height)||lo<last||hi<=lo||height<.01||height>1)throw std::runtime_error("Layer height ranges must be ascending, non-overlapping, and positive.");
        object.layer_config_ranges[{lo,hi}].set_key_value("layer_height",new ConfigOptionFloat(height));last=hi;
    }
}

void bs_apply_layer_profile(ModelObject& object,const json& input) {
    auto profile=input.get<std::vector<double>>();
    if(profile.size()%2 || profile.size()>200000)throw std::runtime_error("Invalid layer height profile.");
    double previous=-1;
    for(size_t i=0;i<profile.size();i+=2) {
        if(!std::isfinite(profile[i]) || !std::isfinite(profile[i+1]) || profile[i]<0 || profile[i]<previous || profile[i+1]<.01 || profile[i+1]>1)
            throw std::runtime_error("Invalid layer height profile.");
        previous=profile[i];
    }
    object.layer_height_profile.set(std::move(profile));
}

// Use Orca's own normalization rather than the desktop Bambu nozzle inventory.
void bs_init_printer_config(DynamicPrintConfig& config) {
    const auto* diameters = config.option<ConfigOptionFloats>("nozzle_diameter");
    const auto* filaments = config.option<ConfigOptionFloats>("filament_diameter");
    const auto extruderCount=diameters ? std::max<size_t>(1,diameters->values.size()) : 1;
    const auto filamentCount=filaments ? std::max<size_t>(1,filaments->values.size()) : 1;
    config.set_num_extruders(extruderCount);
    config.set_num_filaments(filamentCount);
    // Mobile profiles normally contain one column per slot. Duplicating the
    // default index (1,1,...) would treat all slots as variants of filament 1.
    // Preserve grouped variant columns when a project supplies a complete map.
    auto& indices = config.option<ConfigOptionInts>("filament_self_index", true)->values;
    size_t lastSlot = 0;
    for (int slot : indices) {
        if (slot < 1 || size_t(slot) < lastSlot || size_t(slot) > lastSlot + 1) {
            lastSlot = 0;
            break;
        }
        lastSlot = size_t(slot);
    }
    if (lastSlot != filamentCount) {
        indices.resize(filamentCount);
        std::iota(indices.begin(), indices.end(), 1);
    }
    ensure_filament_variant_columns(config, filamentCount);
    normalize_filament_values_to_variants(config);
    config.normalize_fdm_1();
}

static DynamicPrintConfig load_config(const std::string& path) {
    DynamicPrintConfig config;
    config.apply(FullPrintConfig::defaults());
    if (!path.empty()) {
        ConfigSubstitutionContext substitutions(ForwardCompatibilitySubstitutionRule::EnableSilent);
        std::map<std::string,std::string> attributes; std::string reason;
        if (config.load_from_json(path, substitutions, false, attributes, reason) != 0)
            throw std::runtime_error("Cannot load profile: " + reason);
    }
    bs_init_printer_config(config);
    return config;
}
static json config_values(const DynamicPrintConfig& config) {
    json values = json::object();
    for (const auto& key : config.keys()) values[key] = config.option(key)->serialize();
    return values;
}
static json schema(const json& request) {
    auto config = load_config(request.value("profile", ""));
    const auto& printer_keys = Preset::printer_options();
    static const std::unordered_set<std::string> printer_options(printer_keys.begin(), printer_keys.end());
    json fields = json::array();
    for (const auto& key : config.keys()) {
        auto* def = print_config_def.get(key);
        if (!def || def->label.empty()) continue;
        fields.push_back({{"key",key},{"label",def->full_label.empty() ? def->label : def->full_label},{"category",def->category},
            {"printerOption",printer_options.count(key) != 0},
            {"tooltip",def->tooltip},{"unit",def->sidetext},{"type",int(def->type)},
            {"mode",int(def->mode)},{"readonly",def->readonly || key == "post_process"},
            {"multiline",def->multiline},{"enumValues",def->enum_values},{"enumLabels",def->enum_labels},
            {"min",def->min == -FLT_MAX ? json(nullptr) : json(def->min)},
            {"max",def->max == FLT_MAX ? json(nullptr) : json(def->max)},
            {"value",config.option(key)->serialize()}});
    }
    return {{"fields",fields},{"values",config_values(config)},{"filamentKeys",Preset::filament_options()},{"processKeys",Preset::print_options()}};
}

// Delegate Orca compatibility expressions to the same parser as the desktop.
static json compatible_presets(const json& r) {
    auto config=load_config(r.at("profile"));
    DynamicPrintConfig extra;
    extra.set_key_value("printer_preset",new ConfigOptionString(r.at("printer").get<std::string>()));
    extra.set_key_value("num_extruders",new ConfigOptionInt(int(config.option<ConfigOptionFloats>("nozzle_diameter")->values.size())));
    json accepted=json::array();
    for(const auto& preset:r.at("presets")) {
        const auto name=r.at("printer").get<std::string>();
        const auto excluded=preset.value("excluded",std::vector<std::string>{});
        if(std::find(excluded.begin(),excluded.end(),name)!=excluded.end())continue;
        const auto list=preset.value("compatible",std::vector<std::string>{});
        bool match=list.empty() || std::find(list.begin(),list.end(),name)!=list.end();
        if(match && list.empty()) {
            auto condition=preset.value("condition",std::string{});
            if(!condition.empty()) {
                try {match=PlaceholderParser::evaluate_boolean_expression(condition,config,&extra);}
                catch(const std::runtime_error&) {match=true;} // Match desktop policy for malformed expressions.
            }
        }
        if(match)accepted.push_back(preset.at("id"));
    }
    return {{"ids",accepted}};
}

// Use the original typed configuration to capture exactly one user preset.
// The JSON representation is the same one used by the bundled preset catalog.
static json capture_preset(const json& r) {
    auto config=load_config(r.at("profile"));
    for(auto it=r.at("settings").begin();it!=r.at("settings").end();++it)
        if(it.key()!="post_process")config.set_deserialize_strict(it.key(),it.value().get<std::string>());
    bool filament=r.value("filament",false);int slot=r.value("slot",0);
    auto count=config.option<ConfigOptionFloats>("filament_diameter")->values.size();
    if(slot<0 || size_t(slot)>=count)throw std::runtime_error("Invalid filament slot.");
    json values=json::object();
    for(const auto& key:r.value("all",false)?config.keys():(filament?Preset::filament_options():Preset::print_options())) {
        auto* option=config.option(key);if(!option || key=="post_process")continue;
        if(auto* vector=dynamic_cast<const ConfigOptionVectorBase*>(option)) {
            auto parts=vector->vserialize();
            if(filament && !r.value("all",false) && !parts.empty())values[key]=json::array({parts[std::min(size_t(slot),parts.size()-1)]});
            else values[key]=parts;
        } else if(auto* text=dynamic_cast<const ConfigOptionString*>(option))values[key]=text->value;
        else values[key]=option->serialize();
    }
    return {{"config",values}};
}

static json adaptive_layers(const json& r) {
    auto model=Model::read_from_file(r.at("path").get<std::string>());
    if(model.objects.size()!=1)throw std::runtime_error("A single model is required.");
    auto& object=*model.objects.front();
    auto config=load_config(r.at("profile"));
    for(auto it=r.at("settings").begin();it!=r.at("settings").end();++it)
        config.set_deserialize_strict(it.key(),it.value().get<std::string>());
    for(auto it=r.at("objectSettings").begin();it!=r.at("objectSettings").end();++it)
        object.config.set_key_value(it.key(), [&] { DynamicPrintConfig c; c.set_deserialize_strict(it.key(),it.value().get<std::string>()); return c.option(it.key())->clone(); }());
    object.config.set_key_value("extruder",new ConfigOptionInt(r.value("filament",1)));
    const auto box=object.raw_mesh_bounding_box();
    const double height=box.size().z();
    if(height<=0 || height>2000 || object.instances.empty())throw std::runtime_error("Invalid model for adaptive layers.");
    if (object.facets_count() > max_triangles / object.instances.size())
        throw std::runtime_error(model_limit_error);
    object.translate(Vec3d(0,0,-box.min.z()));
    auto params=PrintObject::slicing_parameters(config,object,float(height),Vec3d::Ones());
    float quality=r.value("quality",.5f);
    if(!std::isfinite(quality)||quality<0||quality>1)throw std::runtime_error("Quality must be between 0 and 1.");
    auto profile=layer_height_profile_adaptive(params,object,quality);
    const int radius=r.value("smooth",0);
    if(radius<0||radius>10)throw std::runtime_error("Invalid smoothing.");
    if(radius)profile=smooth_height_profile(profile,params,HeightProfileSmoothingParams(radius,true));
    return {{"profile",profile},{"min",params.min_layer_height},{"max",params.max_layer_height}};
}
// Keep the editable tablet scene inside the 3MF ZIP. The standard model remains
// readable by desktop slicers; this extension preserves local meshes and plates.
static constexpr size_t max_archive_expanded_bytes = 256 * 1024 * 1024;
static constexpr size_t max_archive_entries = 4096;
static constexpr size_t max_import_volumes = 2048;
static constexpr size_t max_tablet_metadata_bytes = 32 * 1024 * 1024;

static void check_input_file(const std::string& path, size_t max_bytes) {
    std::error_code error;
    const auto file = std::filesystem::u8path(path);
    if (!std::filesystem::is_regular_file(file, error) ||
        std::filesystem::file_size(file, error) > max_bytes || error)
        throw std::runtime_error("Input file is missing or exceeds the size limit.");
}

struct ProjectZip {
    mz_zip_archive archive{};
    bool open=false;
    explicit ProjectZip(const std::string& path) {open=mz_zip_reader_init_file(&archive,path.c_str(),0);}
    ~ProjectZip() {if(open) mz_zip_reader_end(&archive);}
    void check_import_budget() {
        if (!open) throw std::runtime_error("Could not read the model archive.");
        const auto count = mz_zip_reader_get_num_files(&archive);
        if (count > max_archive_entries)
            throw std::runtime_error("The model archive contains too many entries.");
        size_t expanded_bytes = 0;
        for (mz_uint i = 0; i < count; ++i) {
            mz_zip_archive_file_stat stat{};
            if (!mz_zip_reader_file_stat(&archive, i, &stat) ||
                stat.m_uncomp_size > max_input_bytes ||
                stat.m_uncomp_size > max_archive_expanded_bytes - expanded_bytes)
                throw std::runtime_error("The model archive exceeds the expanded size limit.");
            expanded_bytes += stat.m_uncomp_size;
        }
    }

    std::string read(const std::string& name, size_t limit, bool optional=false) {
        int index=open ? mz_zip_reader_locate_file(&archive,name.c_str(),nullptr,0) : -1;
        if(index<0 && optional) return {};
        mz_zip_archive_file_stat stat{};
        if(index<0 || !mz_zip_reader_file_stat(&archive,index,&stat) || stat.m_uncomp_size>limit)
            throw std::runtime_error("Missing or oversized tablet project asset");
        std::string result(size_t(stat.m_uncomp_size), '\0');
        if (!mz_zip_reader_extract_to_mem(&archive, mz_uint(index), result.data(), result.size(), 0))
            throw std::runtime_error("Damaged tablet project asset");
        return result;
    }
};

static void check_tablet_project_volume_count(const json& entries) {
    if (!entries.is_array() || entries.size() > max_import_volumes)
        throw std::runtime_error("The tablet project contains too many volumes.");
}

static void check_tablet_mesh_budget(const std::string& bytes, size_t& remaining_triangles) {
    // Each volume has its own binary STL header. The ZIP budget counts all headers.
    if (bytes.size() < binary_stl_header_bytes)
        throw std::runtime_error("Invalid tablet project mesh.");
    const auto* header = reinterpret_cast<const unsigned char*>(bytes.data()) + binary_stl_header_bytes - 4;
    const size_t count = size_t(header[0]) | (size_t(header[1]) << 8) |
                         (size_t(header[2]) << 16) | (size_t(header[3]) << 24);
    const size_t payload_bytes = bytes.size() - binary_stl_header_bytes;
    if (payload_bytes % binary_stl_triangle_bytes || count != payload_bytes / binary_stl_triangle_bytes || count == 0)
        throw std::runtime_error("Invalid tablet project mesh.");
    if (count > remaining_triangles)
        throw std::runtime_error(project_limit_error);
    remaining_triangles -= count;
}

static json read_tablet_project(ProjectZip& zip,const std::string& directory) {
    auto text=zip.read("Metadata/ipad-studio.json",max_tablet_metadata_bytes,true);
    if(text.empty()) return nullptr;
    auto state=json::parse(text);
    if(state.value("version",0)!=1 && state.value("version",0)!=2) throw std::runtime_error("Unsupported tablet project version");
    const auto& entries = state.at("objects");
    check_tablet_project_volume_count(entries);
    json objects = json::array();
    size_t remaining_triangles = max_triangles;
    for(size_t i=0;i<entries.size();++i) {
        auto bytes=zip.read("Metadata/ipad-object-"+std::to_string(i)+".stl",max_input_bytes);
        check_tablet_mesh_budget(bytes, remaining_triangles);
        auto file=directory+"/object-"+std::to_string(i)+".stl";
        boost::nowide::ofstream out(file,std::ios::binary);out.write(bytes.data(),bytes.size());
        if(!out) throw std::runtime_error("Could not unpack tablet project");
        auto item=entries[i];item["path"]=file;objects.push_back(item);
    }
    return {{"tablet",state},{"objects",objects}};
}
static void append_project_asset(const std::string& path,const std::string& name,const std::string& bytes) {
    if(!mz_zip_add_mem_to_archive_file_in_place(path.c_str(),name.c_str(),bytes.data(),bytes.size(),nullptr,0,MZ_DEFAULT_COMPRESSION))
        throw std::runtime_error("Could not save tablet project metadata");
}

static const char* volume_type_name(ModelVolumeType type) {
    switch (type) {
        case ModelVolumeType::MODEL_PART: return "part";
        case ModelVolumeType::NEGATIVE_VOLUME: return "negative";
        case ModelVolumeType::PARAMETER_MODIFIER: return "modifier";
        case ModelVolumeType::SUPPORT_ENFORCER: return "supportEnforcer";
        case ModelVolumeType::SUPPORT_BLOCKER: return "supportBlocker";
        default: return "part";
    }
}

static int volume_extruder(const ModelObject* object, const ModelVolume* volume) {
    if (volume) {
        if (auto* opt = volume->config.get().option<ConfigOptionInt>("extruder"); opt && opt->value > 0)
            return opt->value;
    }
    if (object) {
        if (auto* opt = object->config.get().option<ConfigOptionInt>("extruder"); opt && opt->value > 0)
            return opt->value;
    }
    return 1;
}

static json import_model(const json& request) {
    std::string source=request.at("path"), directory=request.at("directory");
    check_input_file(source, max_input_bytes);
    auto extension=std::filesystem::u8path(source).extension().u8string();std::transform(extension.begin(),extension.end(),extension.begin(),::tolower);
    bool is_archive = extension == ".3mf";
    if (extension == ".amf") {
        boost::nowide::ifstream input(source, std::ios::binary);
        is_archive = input.get() == 'P' && input.get() == 'K';
    }
    std::filesystem::create_directories(std::filesystem::u8path(directory));
    if (is_archive) {
        ProjectZip zip(source);
        zip.check_import_budget();
        if (extension == ".3mf" && !request.value("ignoreTablet",false)) {
            auto tablet = read_tablet_project(zip, directory);
            if (!tablet.is_null()) return tablet;
        }
    }
    DynamicPrintConfig config;
    ConfigSubstitutionContext substitutions(ForwardCompatibilitySubstitutionRule::EnableSilent);
    struct ImportResources {
        PlateDataPtrs plates;std::vector<Preset*> presets;
        ~ImportResources() {for(auto* p:plates)delete p;for(auto* p:presets)delete p;}
    } resources;
    auto& plates=resources.plates;
    Model model;
    if(extension==".svg") {std::string message;if(!load_svg(source.c_str(),&model,message))throw std::runtime_error("SVG: "+message);model.add_default_instances();}
    else if(extension==".step"||extension==".stp") {bool cancelled=false;Step reader(source);if(reader.load()!=Step::Step_Status::LOAD_SUCCESS || reader.mesh(&model,cancelled,false,.03,.5)!=Step::Step_Status::MESH_SUCCESS)throw std::runtime_error("Could not read STEP file.");model.add_default_instances();}
    else if(extension==".3mf") {En3mfType type=En3mfType::From_Other;Semver version;model=Model::read_from_archive(source,&config,&substitutions,type,LoadStrategy::AddDefaultInstances|LoadStrategy::LoadModel|LoadStrategy::LoadConfig,&plates,&resources.presets,&version);}
    else model=Model::read_from_file(source, &config, &substitutions, LoadStrategy::AddDefaultInstances | LoadStrategy::LoadModel | LoadStrategy::LoadConfig, &plates);

    json settings = config_values(config);
    if (extension == ".3mf" &&
        (!settings.contains("filament_colour") ||
         !settings["filament_colour"].is_string() ||
         settings["filament_colour"].get<std::string>().empty())) {
        try {
            ProjectZip zip(source);
            auto projText = zip.read("Metadata/project_settings.config", 8 * 1024 * 1024, true);
            if (!projText.empty()) {
                auto parsed = json::parse(projText, nullptr, false);
                if (parsed.is_object() && parsed.contains("filament_colour")) {
                    const auto& fc = parsed["filament_colour"];
                    if (fc.is_array()) {
                        std::string joined;
                        for (const auto& c : fc) {
                            if (!c.is_string()) continue;
                            if (!joined.empty()) joined.push_back(';');
                            joined += c.get<std::string>();
                        }
                        if (!joined.empty()) settings["filament_colour"] = joined;
                    } else if (fc.is_string() && !fc.get<std::string>().empty()) {
                        settings["filament_colour"] = fc.get<std::string>();
                    }
                }
            }
        } catch (...) {
            // Optional metadata extraction should never fail geometry import.
        }
    }

    json objects=json::array(); size_t total=0; size_t outIndex=0;
    if (model.objects.size() > max_import_volumes)
        throw std::runtime_error("The model contains too many objects.");
    for (size_t i=0;i<model.objects.size();++i) {
        auto* object=model.objects[i];
        if (object->volumes.size() > max_import_volumes || object->instances.size() > max_import_volumes)
            throw std::runtime_error("The model contains too many volumes or instances.");
        json ranges=json::array();
        for(const auto& [range,cfg]:object->layer_config_ranges)
            if(auto* height=cfg.get().option<ConfigOptionFloat>("layer_height"))
                ranges.push_back({range.first,range.second,height->value});

        std::vector<const ModelVolume*> orderedVolumes;
        orderedVolumes.reserve(object->volumes.size());
        for (const auto* v : object->volumes)
            if (v->is_model_part()) orderedVolumes.push_back(v);
        for (const auto* v : object->volumes)
            if (!v->is_model_part()) orderedVolumes.push_back(v);
        if (orderedVolumes.empty()) continue;

        const size_t instanceCount = std::max<size_t>(1, object->instances.size());
        for (size_t instIdx = 0; instIdx < instanceCount; ++instIdx) {
            const ModelInstance* inst = instIdx < object->instances.size() ? object->instances[instIdx] : nullptr;
            std::string rootId;
            for (const auto* v : orderedVolumes) {
                if (rootId.empty() && !v->is_model_part()) continue;
                const auto count = v->mesh().its.indices.size();
                if (count == 0) continue;
                if (count > max_triangles - total)
                    throw std::runtime_error(project_limit_error);
                if (outIndex >= max_import_volumes)
                    throw std::runtime_error("The project contains too many volumes.");
                total += count;
                TriangleMesh mesh(v->mesh());
                mesh.transform(v->get_matrix());
                if (inst) inst->transform_mesh(&mesh);
                auto box = mesh.bounding_box();
                const std::string itemId = "imp-" + std::to_string(outIndex);
                auto file = directory + "/object-" + std::to_string(outIndex++) + ".stl";
                if (!store_stl(file.c_str(), &mesh, true))
                    throw std::runtime_error("Could not convert model");

                const bool isRoot = rootId.empty();
                if (isRoot) rootId = itemId;

                std::string name = v->name;
                if (name.empty() || (orderedVolumes.size() == 1 && !object->name.empty()))
                    name = object->name;
                if (name.empty()) name = v->name;

                json itemSettings = isRoot ? config_values(object->config.get()) : json::object();
                itemSettings.update(config_values(v->config.get()));

                json volumeDetails = json::array({{
                    {"type", int(v->type())},
                    {"materialPaint", !v->mmu_segmentation_facets.empty()},
                    {"supportPaint", !v->supported_facets.empty()},
                    {"seamPaint", !v->seam_facets.empty()},
                    {"fuzzyPaint", !v->fuzzy_skin_facets.empty()}
                }});

                json entry = {
                    {"id", itemId},
                    {"volumeType", volume_type_name(v->type())},
                    {"volumeDetails", volumeDetails},
                    {"layerRanges", isRoot ? ranges : json::array()},
                    {"name", name},
                    {"path", file},
                    {"center", {box.center().x(), box.center().y(), box.min.z()}},
                    {"filament", volume_extruder(object, v)},
                    {"settings", itemSettings},
                    {"volumes", isRoot ? orderedVolumes.size() : size_t(1)}
                };
                if (!isRoot) entry["parentId"] = rootId;
                objects.push_back(std::move(entry));
            }
        }
    }
    return {{"objects",objects},{"settings",settings},
      {"notice","Desktop 3MF imported as geometry, multi-part volumes, and settings. Per-face painting is not yet imported; the original file is unchanged."}};
}
static json write_project(const json& request) {
    Model model;
    std::map<std::string,ModelObject*> roots;
    for(int pass=0;pass<2;++pass) for (const auto& item:request.at("objects")) {
        if(item.contains("parentId") != bool(pass))continue;
        auto loaded=Model::read_from_file(item.at("path").get<std::string>());
        bs_add_scene_volume(model,loaded.mesh(),item,roots);
    }
    auto config=load_config(request.value("profile",""));
    if(request.contains("settings")) for(auto it=request["settings"].begin();it!=request["settings"].end();++it)
        config.set_deserialize_strict(it.key(),it.value().get<std::string>());
    auto path=request.at("path").get<std::string>();
    auto temporary=path+".partial.3mf";
    try {
        PlateData plate;plate.plate_index=0;plate.config.apply(config);
        for(size_t i=0;i<model.objects.size();++i)plate.objects_and_instances.emplace_back(int(i),0);
        StoreParams params;params.path=temporary.c_str();params.model=&model;params.config=&config;params.plate_data_list={&plate};
        params.strategy=SaveStrategy::Zip64|SaveStrategy::Silence;
        if(!store_bbs_3mf(params)) throw std::runtime_error("Could not save Orca 3MF project");
        if(request.contains("tablet")) {
            const auto& tablet = request["tablet"];
            check_tablet_project_volume_count(tablet.at("objects"));
            const auto metadata = tablet.dump();
            if (metadata.size() > max_tablet_metadata_bytes)
                throw std::runtime_error("Missing or oversized tablet project asset");
            append_project_asset(temporary, "Metadata/ipad-studio.json", metadata);
            size_t remaining_triangles = max_triangles;
            size_t i=0;
            for(const auto& item:request.at("objects")) {
                const auto local_path = item.at("localPath").get<std::string>();
                check_input_file(local_path, max_input_bytes);
                boost::nowide::ifstream in(local_path, std::ios::binary);
                if(!in) throw std::runtime_error("Cannot read local project mesh");
                std::string bytes((std::istreambuf_iterator<char>(in)),std::istreambuf_iterator<char>());
                check_tablet_mesh_budget(bytes, remaining_triangles);
                append_project_asset(temporary,"Metadata/ipad-object-"+std::to_string(i++)+".stl",bytes);
            }
            check_input_file(temporary, max_input_bytes);
            ProjectZip(temporary).check_import_budget();
        }
        std::filesystem::rename(std::filesystem::u8path(temporary), std::filesystem::u8path(path));
    } catch(...) {boost::nowide::remove(temporary.c_str());throw;}
    return {{"path",path}};
}
static json preview(const json& request) {
    constexpr size_t max_segments = 3000000;
    constexpr size_t max_layers = 100000;
    const std::string path = request.at("path");
    check_input_file(path, max_input_bytes);
    GCodeProcessor processor;
    const auto check_result_budget = [&] {
        const auto& result = processor.get_result();
        if (result.moves.size() > max_segments || result.lines_ends.size() > max_segments)
            throw std::runtime_error("The toolpath exceeds the preview processing limit.");
    };
    processor.process_file(path, check_result_budget);
    check_result_budget();
    const auto& result=processor.get_result();
    std::map<int,json> layers;
    Vec3f previous=Vec3f::Zero(); size_t segments=0;
    for (const auto& move:result.moves) {
        const bool extrusion=move.type==EMoveType::Extrude;
        const bool travel=move.type==EMoveType::Travel;
        const float z=move.print_z > 0 ? move.print_z : move.position.z();
        if((extrusion||travel) && z>0) {
            if (!std::isfinite(z) || z > double(std::numeric_limits<int>::max()) / 10000)
                throw std::runtime_error("Invalid toolpath layer height.");
            int layer=int(std::round(double(z)*10000));
            auto [entry, added] = layers.try_emplace(layer, json::array());
            if (added && layers.size() > max_layers)
                throw std::runtime_error("The toolpath contains too many layers.");
            auto append=[&](const Vec3f& p) {
                if(++segments>max_segments) throw std::runtime_error("Toolpath preview exceeds three million segments.");
                entry->second.push_back({previous.x(),previous.y(),previous.z(),p.x(),p.y(),p.z(),move.width,
                    extrusion ? int(move.extrusion_role) : -1,int(move.extruder_id),move.feedrate});
                previous=p;
            };
            // Orca expands arcs into linear moves in GCodeProcessor.
            append(move.position);
        }
        previous=move.position;
    }
    json output={{"layers",json::array()},{"seconds",result.print_statistics.modes[0].time},{"segments",segments}};
    for (auto& pair:layers) {
        json layer = {{"z", pair.first / 10000.}};
        layer["segments"] = std::move(pair.second);
        output["layers"].push_back(std::move(layer));
    }
    std::string out=request.at("output");
    boost::nowide::ofstream file(out); file<<output;
    if(!file) throw std::runtime_error("Could not write toolpath preview");
    return {{"path",out},{"layers",layers.size()},{"seconds",result.print_statistics.modes[0].time},{"segments",segments}};
}

extern std::string bs_text_svg(const std::string&,double);
static TriangleMesh read_workspace_mesh(const std::string& path) {
    auto model = Model::read_from_file(path);
    size_t remaining_triangles = max_triangles;
    for (const auto* object : model.objects) {
        const size_t instances = object->instances.size();
        if (instances == 0) continue;
        const size_t count = object->facets_count();
        if (count > remaining_triangles / instances)
            throw std::runtime_error(model_limit_error);
        remaining_triangles -= count * instances;
    }
    return model.mesh();
}

static json orient_object(const json& r) {
    orientation::OrientMesh item;
    item.mesh = read_workspace_mesh(r.at("path").get<std::string>());
    const auto box = item.mesh.bounding_box();
    if(item.mesh.its.indices.size() < 4 ||
       item.mesh.empty() || !box.min.allFinite() || !box.max.allFinite() ||
       box.size().minCoeff() < 0.000001 || std::abs(item.mesh.volume()) < 0.000001)
        throw std::runtime_error("Automatic orientation requires a solid 3D model.");
    for(const auto& v : item.mesh.its.vertices)
        if(!v.allFinite()) throw std::runtime_error("Invalid model coordinates.");
    auto config = load_config(r.value("profile", ""));
    if(r.contains("settings")) for(auto it=r["settings"].begin();it!=r["settings"].end();++it)
        config.set_deserialize_strict(it.key(),it.value().get<std::string>());
    item.overhang_angle = r.value("overhangAngle", double(config.opt_int("support_threshold_angle")));
    if(!std::isfinite(item.overhang_angle) || item.overhang_angle < 0 || item.overhang_angle > 90)
        throw std::runtime_error("Invalid overhang angle.");
    const auto fan = config.option<ConfigOptionEnum<FanDirection>>("fan_direction");
    if(fan && fan->value != FanDirection::fdUndefine && config.opt_bool("auxiliary_fan")) {
        item.has_cooling_fan = true;
        item.cooling_direction = fan->value == FanDirection::fdRight ? Vec3d(1,0,0) : Vec3d(-1,0,0);
    }
    // Use the Orca desktop orientation defaults.
    orientation::OrientParams params;
    params.min_volume=false; params.parallel=true;
    params.progressind=[](unsigned, std::string) {};
    params.stopcondition=[] { return false; };
    orientation::OrientMeshs items; items.emplace_back(std::move(item));
    tbb::global_control threads(tbb::global_control::max_allowed_parallelism, 4);
    tbb::task_arena arena(4);
    arena.execute([&] { orientation::orient(items, {}, params); });
    const auto angles = r.at("rotation").get<std::vector<double>>();
    if(angles.size()!=3 || !std::all_of(angles.begin(),angles.end(),[](double a) { return std::isfinite(a); }))
        throw std::runtime_error("Invalid object rotation.");
    const Matrix3d previous = Geometry::rotation_transform(Vec3d(angles[0],angles[1],angles[2]) * (PI/180.)).linear();
    const Matrix3d combined = items[0].rotation_matrix_vertical * items[0].rotation_matrix * previous;
    if(!combined.allFinite() || std::abs(combined.determinant()-1.) > 0.0001)
        throw std::runtime_error("No valid orientation found.");
    const Vec3d rotation = Geometry::extract_euler_angles(combined) * (180./PI);
    return {{"rotation", {rotation.x(),rotation.y(),rotation.z()}}};
}

static json geometry(const json& r) {
    const std::string action=r.at("action"),dir=r.at("directory");
    std::filesystem::create_directories(std::filesystem::u8path(dir));
    std::vector<TriangleMesh> meshes;
    if(action=="cube" || action=="sphere" || action=="cylinder" || action=="text") {
        double size=r.value("size",20.),height=r.value("height",20.);
        if(!std::isfinite(size)||!std::isfinite(height)||size<.1||size>1000||height<.1||height>1000)throw std::runtime_error("Invalid dimensions");
        if(action=="cube")meshes.push_back(TriangleMesh(its_make_cube(size,size,height)));
        if(action=="sphere")meshes.push_back(TriangleMesh(its_make_sphere(size/2,2*PI/90)));
        if(action=="cylinder")meshes.push_back(TriangleMesh(its_make_cylinder(size/2,height,2*PI/90)));
        if(action=="text") {
            auto text=r.at("text").get<std::string>();
            if(text.empty()||text.size()>500)throw std::runtime_error("Text must be 1 to 500 bytes long.");
            auto svg=dir+"/text.svg";{boost::nowide::ofstream f(svg);f<<bs_text_svg(text,size);}
            Model model;std::string message;if(!load_svg(svg.c_str(),&model,message))throw std::runtime_error("Text outline: "+message);model.add_default_instances();TriangleMesh mesh=model.mesh();
            auto box=mesh.bounding_box();if(mesh.empty()||box.size().z()<=0)throw std::runtime_error("The font contains no extrudable outline.");
            mesh.scale(Vec3f(1,1,height/box.size().z()));meshes.push_back(std::move(mesh));
        }
    } else {
        TriangleMesh mesh=read_workspace_mesh(r.at("path").get<std::string>());
        if(action=="simplify") {
            const auto target=r.at("triangles").get<int>();
            if(target<4 || target>=int(mesh.its.indices.size()))throw std::runtime_error("The target must be between 4 and the current triangle count.");
            its_quadric_edge_collapse(mesh.its,uint32_t(target));
            meshes.push_back(std::move(mesh));
        }
        else if(action=="split")meshes=mesh.split();
        else if(action=="cut") {
            const auto original=mesh.bounding_box();
            Vec3d origin(0,0,r.value("z",original.center().z())),normal(0,0,1);
            if(r.contains("normal")) {
                const auto n=r.at("normal").get<std::vector<double>>(),o=r.at("origin").get<std::vector<double>>();
                if(n.size()!=3||o.size()!=3)throw std::runtime_error("Invalid cut plane.");
                normal=Vec3d(n[0],n[1],n[2]);origin=Vec3d(o[0],o[1],o[2]);
            }
            if(!origin.allFinite()||!normal.allFinite()||normal.norm()<.00001)throw std::runtime_error("Invalid cut plane.");
            normal.normalize();
            Transform3d plane=Transform3d::Identity();
            plane.linear()=Eigen::Quaterniond::FromTwoVectors(normal,Vec3d::UnitZ()).toRotationMatrix();
            if(r.contains("planeXAxis")) {
                const auto a=r.at("planeXAxis").get<std::vector<double>>();
                if(a.size()!=3)throw std::runtime_error("Invalid connector axes.");
                Vec3d u(a[0],a[1],a[2]);
                if(!u.allFinite()||u.norm()<.00001||std::abs(u.normalized().dot(normal))>.00001)
                    throw std::runtime_error("The connector axis must lie on the cut plane.");
                u.normalize();plane.linear().row(0)=u.transpose();
                plane.linear().row(1)=normal.cross(u).transpose();plane.linear().row(2)=normal.transpose();
            }
            plane.translation()=-plane.linear()*origin;
            mesh.transform(plane);
            auto box=mesh.bounding_box();
            if(box.min.z()>=-.00001||box.max.z()<=.00001)throw std::runtime_error("The cut plane must be inside the object.");
            const bool keepLower=r.value("keepLower",true),keepUpper=r.value("keepUpper",true),layFlat=r.value("layFlat",false);
            if(!keepLower&&!keepUpper)throw std::runtime_error("Keep at least one cut half.");
            const std::string connector=r.value("connectorType",r.value("connectorDiameter",0.)!=0?std::string("dowel"):std::string("none"));
            if(connector!="none" && connector!="dowel" && connector!="dovetail")throw std::runtime_error("Unknown connector type.");
            std::vector<TriangleMesh> halves;
            if(connector=="dovetail") {
                const double width=r.value("dovetailWidth",8.),height=r.value("dovetailDepth",4.),angle=r.value("dovetailAngle",60.);
                const double direction=r.value("dovetailDirection",0.),widthGap=r.value("connectorClearance",.2),depthGap=r.value("dovetailDepthClearance",.2);
                const double x=r.value("dovetailX",0.),y=r.value("dovetailY",0.);
                if(!std::isfinite(width)||!std::isfinite(height)||!std::isfinite(angle)||!std::isfinite(direction)||!std::isfinite(widthGap)||!std::isfinite(depthGap)||!std::isfinite(x)||!std::isfinite(y) ||
                   width<2||width>100||height<1||height>30||angle<30||angle>80||std::abs(direction)>360||widthGap<0||widthGap>1||depthGap<0||depthGap>1||widthGap>=width*.25||depthGap>=height*.25||!keepLower||!keepUpper)
                    throw std::runtime_error("Invalid dovetail: width 2–100 mm, height 1–30 mm, angle 30–80°, clearance up to 1 mm and below one quarter of the dimension; keep both halves.");
                if(mesh.its.indices.size()>300000)throw std::runtime_error("Dovetail cuts are limited to 300,000 triangles.");
                Transform3d axis=Transform3d::Identity();axis.linear()=Eigen::AngleAxisd(direction*PI/180,Vec3d::UnitZ()).toRotationMatrix();axis.translation()=Vec3d(x,y,0);
                auto local=mesh;local.transform(axis.inverse());const auto bounds=local.bounding_box();
                const double halfWide=width*.5+height/std::tan(angle*PI/180);
                if(bounds.min.z()>=-height*.5 || bounds.max.z()<=height*.5 || bounds.min.x()>=-halfWide || bounds.max.x()<=halfWide)
                    throw std::runtime_error("The dovetail does not fit entirely within the cut area. Reduce the width/height or change its position.");
                Model source;auto* object=source.add_object("Dovetail","model.stl",local);object->add_instance();
                Cut cut(object,0,Transform3d::Identity(),ModelObjectCutAttribute::KeepUpper|ModelObjectCutAttribute::KeepLower);
                Cut::Groove groove;groove.width=width;groove.depth=height;groove.flaps_angle=angle*PI/180;groove.angle=0;
                groove.width_tolerance=widthGap;groove.depth_tolerance=depthGap;
                const auto& result=cut.perform_with_groove(groove,Transform3d::Identity(),1,0,float(bounds.size().norm()*.5));
                if(result.size()!=2)throw std::runtime_error("The dovetail does not produce two connected cut halves.");
                // The native cut returns upper, lower. Keep the existing common placement order.
                halves.push_back(result[1]->mesh());halves.push_back(result[0]->mesh());
                // Upstream retains adjacent closed shells from its seven plane cuts.
                // Fuse their coincident internal faces before exporting standalone STL halves.
                for(auto& half:halves) {
                    // Repeated plane transforms can separate coincident caps by a few
                    // float ULPs. Weld at 0.00001 mm before the exact self-union.
                    for(auto& vertex:half.its.vertices)for(int axis=0;axis<3;++axis)
                        vertex[axis]=float(std::round(double(vertex[axis])*100000.)/100000.);
                    its_merge_vertices(half.its);its_remove_degenerate_faces(half.its);
                    MeshBoolean::self_union(half);
                    half.transform(axis);
                }
                if(halves[0].empty()||halves[1].empty()||halves[0].bounding_box().max.z()<height*.5-.01||halves[1].bounding_box().min.z()>-height*.5+depthGap+.01)
                    throw std::runtime_error("The dovetail does not intersect supporting geometry in both halves.");
            } else {
                indexed_triangle_set upper,lower;cut_mesh(mesh.its,0,&upper,&lower,true);
                halves.emplace_back(std::move(lower));halves.emplace_back(std::move(upper));
            }
            const double diameter=r.value("connectorDiameter",0.),depth=r.value("connectorDepth",4.),clearance=r.value("connectorClearance",.2);
            std::vector<TriangleMesh> pins;
            if(connector=="dowel") {
                if(!std::isfinite(diameter)||!std::isfinite(depth)||!std::isfinite(clearance)||diameter<1||diameter>30||depth<1||depth>30||clearance<0||clearance>1||!keepLower||!keepUpper)
                    throw std::runtime_error("Invalid connector. Both halves must be kept.");
                if(mesh.its.indices.size()>300000)throw std::runtime_error("Connectors are limited to 300,000 triangles.");
                auto positions=r.value("connectorPositions",json::array({{0,0}}));
                if(!positions.is_array()||positions.empty()||positions.size()>16)throw std::runtime_error("Use 1 to 16 connector positions.");
                for(size_t i=0;i<positions.size();++i)for(size_t j=0;j<i;++j) {
                    const auto a=positions[i].get<std::vector<double>>(),b=positions[j].get<std::vector<double>>();
                    if(a.size()!=2||b.size()!=2)throw std::runtime_error("Invalid connector position.");
                    if(std::hypot(a[0]-b[0],a[1]-b[1])<=diameter+clearance+.0001)
                        throw std::runtime_error("Dowels must not touch or overlap.");
                }
                for(const auto& row:positions) {
                    if(!row.is_array()||row.size()!=2)throw std::runtime_error("Invalid connector position.");
                    const double x=row[0],y=row[1];if(!std::isfinite(x)||!std::isfinite(y))throw std::runtime_error("Invalid connector position.");
                    TriangleMesh socket(its_make_cylinder((diameter+clearance)/2,depth*2,2*PI/48));socket.translate(Vec3f(x,y,-depth));
                    for(auto& half:halves) {
                        const double before=std::abs(half.volume());std::vector<TriangleMesh> pieces;
                        MeshBoolean::mcut::make_boolean(half,socket,pieces,"A_NOT_B");TriangleMesh joined;
                        for(auto& piece:pieces)joined.merge(piece);
                        if(joined.empty()||before-std::abs(joined.volume())<PI*std::pow((diameter+clearance)/2,2)*depth*.98)throw std::runtime_error("The connector does not extend far enough into both cut halves.");
                        half=std::move(joined);
                    }
                    TriangleMesh pin(its_make_cylinder(diameter/2,depth*2-clearance,2*PI/48));
                    pin.translate(Vec3f(original.max.x()+diameter*(2+pins.size()*1.5),original.center().y(),0));pins.push_back(std::move(pin));
                }
            }
            for(size_t i=0;i<halves.size();++i) {
                if((i==0&&!keepLower)||(i==1&&!keepUpper))continue;
                if(layFlat) {
                    if(i==0)halves[i].rotate_x(PI);
                    auto b=halves[i].bounding_box();
                    halves[i].translate(Vec3f(original.center().x()-b.center().x(),original.center().y()-b.center().y(),-b.min.z()));
                } else halves[i].transform(plane.inverse());
                meshes.push_back(std::move(halves[i]));
            }
            for(auto& pin:pins)meshes.push_back(std::move(pin));
        } else if(action=="union"||action=="difference"||action=="intersection") {
            auto other=Model::read_from_file(r.at("other").get<std::string>());auto b=other.mesh();
            if(mesh.its.indices.size()+b.its.indices.size()>300000)throw std::runtime_error("Boolean operations are limited to 300,000 triangles.");
            MeshBoolean::mcut::make_boolean(mesh,b,meshes,action=="union"?"UNION":action=="difference"?"A_NOT_B":"INTERSECTION");
        } else throw std::runtime_error("Unknown geometry operation");
    }
    json result=json::array();size_t count=0;
    for(auto& mesh:meshes) {
        if(mesh.empty())continue;
        if (mesh.its.indices.size() > max_triangles - count)
            throw std::runtime_error("The result exceeds 2,097,150 triangles.");
        count += mesh.its.indices.size();
        auto box=mesh.bounding_box();std::string path=dir+"/result-"+std::to_string(result.size())+".stl";
        if(!store_stl(path.c_str(),&mesh,true))throw std::runtime_error("Geometry could not be saved.");
        result.push_back({{"path",path},{"center",{box.center().x(),box.center().y(),box.min.z()}},{"triangles",mesh.its.indices.size()},{"volume",mesh.volume()}});
    }
    if(result.empty())throw std::runtime_error("The operation produces no printable geometry.");
    return {{"objects",result}};
}

const char* bs_workspace(const char* input) {
    static thread_local std::string response;
    try {
        std::lock_guard<std::mutex> lock(bs_engine_mutex);
        const char* tmpdir = boost::nowide::getenv("TMPDIR");
        set_temporary_dir((tmpdir && *tmpdir) ? std::string(tmpdir) : std::filesystem::temp_directory_path().u8string());
        auto request=json::parse(input); auto operation=request.at("operation");
        json value;
        if(operation=="schema") value=schema(request);
        else if(operation=="compatible_presets") value=compatible_presets(request);
        else if(operation=="validate_profile") {
            auto config=load_config(request.at("profile"));
            value={{"model",config.opt_string("printer_model")},{"nozzles",config.option<ConfigOptionFloats>("nozzle_diameter")->values},
                   {"bed",config.option("printable_area")->serialize()},{"errors",config.validate()}};
        }
        else if(operation=="capture_preset") value=capture_preset(request);
        else if(operation=="adaptive_layers") value=adaptive_layers(request);
        else if(operation=="import") value=import_model(request);
        else if(operation=="project") value=write_project(request);
        else if(operation=="preview") value=preview(request);
        else if(operation=="geometry") value=geometry(request);
        else if(operation=="orient") value=orient_object(request);
        else throw std::runtime_error("Unknown workspace operation");
        response=json({{"result",value}}).dump();
    } catch(const std::exception& e) {response=json({{"error",e.what()}}).dump();}
      catch(...) {response=json({{"error","Native workspace operation failed"}}).dump();}
    return response.c_str();
}
