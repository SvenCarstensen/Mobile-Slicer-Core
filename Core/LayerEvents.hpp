#pragma once

#include "libslic3r/Model.hpp"
#include "libslic3r/PrintConfig.hpp"
#include <nlohmann/json.hpp>
#include <algorithm>
#include <cmath>
#include <boost/nowide/fstream.hpp>
#include <locale>
#include <map>
#include <sstream>
#include <stdexcept>
#include <string_view>

namespace bs_layer_events {

inline constexpr int max_events = 256;
inline constexpr int max_height = 100000000;
inline constexpr const char* invalid = "Invalid layer events.";
inline constexpr const char* unsupported = "The printer preset does not support this layer event.";
inline constexpr const char* unmatched = "A layer event no longer matches an exact printed layer. Review the plate's layer events.";
inline constexpr const char* mode = "Layer events require printing by layer without spiral mode.";
inline constexpr const char* single_filament = "A manual filament change requires one filament in the print.";
inline constexpr std::string_view marker_prefix = "; MOBILE_SLICER_LAYER_EVENT ";

struct Event {
    std::string kind;
    std::string color;
    std::string command;
};

inline std::string preset_command(const std::string& gcode) {
    std::istringstream lines(gcode);
    std::string line, command;
    while (std::getline(lines, line)) {
        std::istringstream code(line.substr(0, line.find(';')));
        std::string word, command_line;
        while (code >> word) {
            if (!command_line.empty()) command_line += ' ';
            command_line += word;
        }
        if (command_line.empty()) continue;
        if (!command.empty()) return {};
        command = command_line;
    }
    return command;
}

inline bool supported_command(const std::string& kind, const std::string& command,
                              const std::string& flavor, bool bambu) {
    const bool marlin = flavor == "marlin" || flavor == "marlin2";
    const bool klipper = flavor == "klipper";
    const bool reprap = flavor == "reprapfirmware";
    if (kind == "filament_change") {
        return !bambu && ((klipper && command == "PAUSE") ||
            ((marlin || klipper) && (command == "M600" || command == "M600 B10")));
    }
    if (bambu) return marlin && command == "M400 U1";
    return (klipper && (command == "PAUSE" || command == "M25" || command == "M601")) ||
        (marlin && (command == "M0" || command == "M25" || command == "M601")) ||
        (reprap && (command == "M25" || command == "M226" || command == "M601"));
}

inline std::string marker(int height, const std::string& kind) {
    return std::string(marker_prefix) + kind + " " + std::to_string(height);
}

inline std::map<int, Event> apply(Slic3r::Model& model, const Slic3r::DynamicPrintConfig& config,
                                  const nlohmann::json& options, bool bambu) {
    const auto found = options.find("layer_events");
    if (found == options.end()) return {};
    const auto& records = *found;
    if (!records.is_array() || records.empty() || records.size() > max_events)
        throw std::runtime_error(invalid);
    if (config.option("print_sequence")->serialize() != "by layer" || config.opt_bool("spiral_mode"))
        throw std::runtime_error(mode);
    const auto flavor = config.option("gcode_flavor")->serialize();
    const auto command = preset_command(config.opt_string("machine_pause_gcode"));
    std::map<int, Event> events;
    for (const auto& record : records) {
        if (!record.is_object() || !record.contains("z") || !record["z"].is_number_integer() ||
            !record.contains("kind") || !record["kind"].is_string())
            throw std::runtime_error(invalid);
        const auto raw_height = record["z"].get<double>();
        if (raw_height <= 0 || raw_height > max_height) throw std::runtime_error(invalid);
        const int height = static_cast<int>(raw_height);
        const auto kind = record["kind"].get<std::string>();
        if (kind != "pause" && kind != "filament_change") throw std::runtime_error(invalid);
        std::string color;
        if (kind == "filament_change") {
            if (record.size() != 3 || !record.contains("color") || !record["color"].is_string())
                throw std::runtime_error(invalid);
            color = record["color"].get<std::string>();
            if (color.size() != 7 || color.front() != '#' || color.find_first_not_of("0123456789ABCDEF", 1) != std::string::npos)
                throw std::runtime_error(invalid);
        } else if (record.size() != 2) throw std::runtime_error(invalid);
        if (!supported_command(kind, command, flavor, bambu)) throw std::runtime_error(unsupported);
        if (!events.emplace(height, Event{kind, color, command}).second) throw std::runtime_error(invalid);
    }
    auto& native = model.plates_custom_gcodes[model.curr_plate_index];
    native.mode = Slic3r::CustomGCode::SingleExtruder;
    for (const auto& [height, event] : events) {
        // Orca's Bambu-derived emitter disables its native ColorChange branch.
        // Use its layer placement with an internally generated, allowlisted command.
        native.gcodes.push_back({height / 10000., Slic3r::CustomGCode::Custom, 0, event.color,
            marker(height, event.kind) + "\n" + event.command});
    }
    return events;
}

inline int parse_height(const std::string& line) {
    const auto colon = line.find(':');
    std::istringstream value(line.substr(colon + 1));
    value.imbue(std::locale::classic());
    double height = 0;
    if (!(value >> height) || !std::isfinite(height) || height <= 0 || height > max_height / 10000.)
        return 0;
    return static_cast<int>(std::round(height * 10000));
}

inline void verify(const std::string& path, const std::map<int, Event>& events) {
    if (events.empty()) return;
    boost::nowide::ifstream file(path);
    if (!file) throw std::runtime_error(unmatched);
    std::string line;
    std::map<int, int> layer_count, event_count;
    int height = 0, layer = 0;
    bool reading_height = false;
    while (std::getline(file, line)) {
        if (!line.empty() && line.back() == '\r') line.pop_back();
        if (line == ";LAYER_CHANGE" || line == "; CHANGE_LAYER") {
            height = 0;
            ++layer;
            reading_height = true;
            continue;
        }
        if (reading_height) {
            reading_height = false;
            if (line.rfind(";Z:", 0) == 0 || line.rfind("; Z_HEIGHT:", 0) == 0) {
                height = parse_height(line);
                if (events.count(height)) ++layer_count[height];
            }
        }
        if (line.rfind(marker_prefix, 0) != 0) continue;
        const auto event = events.find(height);
        if (layer <= 1 || event == events.end() || line != marker(height, event->second.kind) ||
            ++event_count[height] != 1 || !std::getline(file, line)) throw std::runtime_error(unmatched);
        if (!line.empty() && line.back() == '\r') line.pop_back();
        if (line != event->second.command) throw std::runtime_error(unmatched);
    }
    if (!file.eof()) throw std::runtime_error(unmatched);
    for (const auto& [height, event] : events) {
        if (layer_count[height] != 1 || event_count[height] != 1) throw std::runtime_error(unmatched);
    }
}

} // namespace bs_layer_events
