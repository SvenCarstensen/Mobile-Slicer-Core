#pragma once
#include "libslic3r/Model.hpp"
#include <nlohmann/json.hpp>
#include <map>

// World-space meshes retain triangle order, including painted face IDs.
void bs_add_scene_volume(Slic3r::Model&, Slic3r::TriangleMesh, const nlohmann::json&,
                        std::map<std::string,Slic3r::ModelObject*>&);
