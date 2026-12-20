#include "ModelEditing.hpp"
#include "libslic3r/TriangleSelector.hpp"
using namespace Slic3r;
using json=nlohmann::json;
extern void bs_apply_layer_ranges(ModelObject&,const json&);
extern void bs_apply_layer_profile(ModelObject&,const json&);

static ModelVolumeType volume_type(const std::string& kind) {
    if(kind=="part")return ModelVolumeType::MODEL_PART;
    if(kind=="negative")return ModelVolumeType::NEGATIVE_VOLUME;
    if(kind=="modifier")return ModelVolumeType::PARAMETER_MODIFIER;
    if(kind=="supportEnforcer")return ModelVolumeType::SUPPORT_ENFORCER;
    if(kind=="supportBlocker")return ModelVolumeType::SUPPORT_BLOCKER;
    throw std::runtime_error("Unknown volume type.");
}
static void paint(ModelVolume& volume,const json& data) {
    if(!data.is_object())throw std::runtime_error("Invalid painting data.");
    for(auto it=data.begin();it!=data.end();++it) {
        FacetsAnnotation* target=nullptr; int limit=2;
        if(it.key()=="material") {target=&volume.mmu_segmentation_facets;limit=16;}
        else if(it.key()=="support")target=&volume.supported_facets;
        else if(it.key()=="seam")target=&volume.seam_facets;
        else if(it.key()=="fuzzy")target=&volume.fuzzy_skin_facets;
        else throw std::runtime_error("Unknown brush.");
        const auto& faces=it.value();
        const auto count=volume.mesh().its.indices.size();
        if(faces.is_string() ? faces.get_ref<const std::string&>().size()!=count :
           (!faces.is_array() || faces.size()>count))
            throw std::runtime_error("Invalid face list.");
        TriangleSelector selector(volume.mesh());
        if(faces.is_string()) {
            const auto& states=faces.get_ref<const std::string&>();
            for(size_t face=0;face<count;face++) {
                const char code=states[face];
                const int state=code>='0'&&code<='9' ? code-'0' :
                    code>='A'&&code<='G' ? code-'A'+10 : -1;
                if(state<0||state>limit)throw std::runtime_error("Invalid painted face.");
                if(state!=0)selector.set_facet(int(face),EnforcerBlockerType(state));
            }
        } else {
            for(const auto& row:faces) {
                if(!row.is_array()||row.size()!=2||!row[0].is_number_integer()||!row[1].is_number_integer())throw std::runtime_error("Invalid painted face.");
                const auto face=row[0].get<int64_t>(),state=row[1].get<int64_t>();
                if(face<0||face>=int64_t(count)||state<1||state>limit)throw std::runtime_error("Painted face is outside the model.");
                selector.set_facet(int(face),EnforcerBlockerType(state));
            }
        }
        target->set(selector);
    }
}
void bs_add_scene_volume(Model& model,TriangleMesh mesh,const json& item,std::map<std::string,ModelObject*>& roots) {
    const auto parent=item.value("parentId",std::string{}), kind=item.value("volumeType",std::string("part"));
    ModelObject* object=nullptr;ModelVolume* volume=nullptr;
    if(parent.empty()) {
        if(kind!="part")throw std::runtime_error("Additional volume has no parent object.");
        const auto id=item.value("id",std::to_string(roots.size()));
        if(roots.count(id))throw std::runtime_error("Duplicate object ID.");
        const auto name=item.value("name",std::string("Object"));
        object=model.add_object(name.c_str(),"model.stl",std::move(mesh));
        object->add_instance();roots[id]=object;volume=object->volumes.front();
        if(item.contains("layerRanges"))bs_apply_layer_ranges(*object,item["layerRanges"]);
        if(item.contains("layerProfile"))bs_apply_layer_profile(*object,item["layerProfile"]);
    } else {
        auto found=roots.find(parent);if(found==roots.end())throw std::runtime_error("The parent object of the additional volume is missing.");
        object=found->second;volume=object->add_volume(std::move(mesh),volume_type(kind));
    }
    volume->name=item.value("name",std::string("Volume"));
    auto& config=parent.empty()?object->config:volume->config;
    if(item.contains("settings"))for(auto it=item["settings"].begin();it!=item["settings"].end();++it) {
        DynamicPrintConfig c;c.set_deserialize_strict(it.key(),it.value().get<std::string>());
        config.set_key_value(it.key(),c.option(it.key())->clone());
    }
    const int filament=item.value("filament",1);
    if(filament<0||filament>16)throw std::runtime_error("Invalid filament.");
    config.set_key_value("extruder",new ConfigOptionInt(filament));
    if(item.contains("paint"))paint(*volume,item["paint"]);
}
