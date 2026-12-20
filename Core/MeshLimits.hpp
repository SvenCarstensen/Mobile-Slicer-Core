#pragma once

#include <cstddef>

namespace bs_mesh_limits {
inline constexpr std::size_t max_input_bytes = 100 * 1024 * 1024;
inline constexpr std::size_t binary_stl_header_bytes = 84;
inline constexpr std::size_t binary_stl_triangle_bytes = 50;
inline constexpr std::size_t max_triangles =
    (max_input_bytes - binary_stl_header_bytes) / binary_stl_triangle_bytes;
inline constexpr char model_limit_error[] = "The model exceeds 2,097,150 triangles.";
inline constexpr char project_limit_error[] = "The project exceeds 2,097,150 triangles.";
}
