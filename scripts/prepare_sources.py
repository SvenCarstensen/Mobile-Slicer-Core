#!/usr/bin/env python3
"""Prepare the pinned OrcaSlicer engine without modifying the upstream checkout."""
import argparse
import json
from pathlib import Path
import re
import shutil
import subprocess

def write_if_changed(path, content):
    if not path.exists() or path.read_text() != content:
        path.write_text(content)


root = Path(__file__).resolve().parents[1]
upstream = root / 'Vendor/OrcaSlicer'
destination = root / 'Build/orca-engine-source'
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--upstream-commit', help='OrcaSlicer source revision for a checkout without Git metadata')
args = parser.parse_args()
commit = args.upstream_commit
if not commit and not (upstream / '.git').exists() and (root / 'revisions.json').is_file():
    # The helper's source offer contains the dependencies without Git metadata.
    recorded = json.loads((root / 'revisions.json').read_bytes())
    catalog = json.loads((root / 'resources/assets/profiles/sources.json').read_bytes())
    commit = recorded.get('Vendor/OrcaSlicer')
    if commit != catalog['commit'] or recorded.get('Vendor/BambuStudio') != catalog['supplementalSource']['commit']:
        parser.error('the source archive and catalog revisions do not match')
elif not commit:
    commit = subprocess.check_output(['git', '-C', str(upstream), 'rev-parse', 'HEAD'], text=True).strip()
if not isinstance(commit, str) or not re.fullmatch(r'[0-9a-f]{40}', commit):
    parser.error('the OrcaSlicer source revision must be a full Git commit hash')
marker = destination / '.upstream-commit'
if not marker.exists() or marker.read_text() != commit:
    if destination.exists():
        shutil.rmtree(destination)
    destination.mkdir(parents=True)
    for folder in ['src', 'cmake', 'deps_src']:
        shutil.copytree(upstream / folder, destination / folder)
    marker.write_text(commit)

# Keep the mobile bridge and slicer headers tied to the prepared engine.
release = (upstream / 'version.inc').read_text()
versions = []
for name in ('SoftFever_VERSION', 'SLIC3R_VERSION'):
    entry = re.search(rf'^set\({name} "([0-9.]+)"\)', release, re.M)
    if not entry:
        raise RuntimeError(f'Missing {name} in OrcaSlicer version.inc')
    versions.append(f'set({name} "{entry[1]}")')
versions.append(f'set(SLIC3R_COMPILE_VERSION "{commit}")')
write_if_changed(destination / 'version.cmake', '\n'.join(versions) + '\n')

original = (upstream / 'src/libslic3r/CMakeLists.txt').read_text()
source_list = re.search(r'set\(lisbslic3r_sources\n(.*?)\n\)', original, re.S).group(1)
paths = [p.strip() for p in source_list.splitlines() if p.strip() and not p.lstrip().startswith('#')]
# FFF slicing uses shared resin geometry, but not OpenVDB hollowing or resin export.
paths = [p for p in paths if not p.startswith('SLAPrint') and p not in ['SLA/Hollowing.cpp', 'Format/SL1.cpp']]
paths += ['CutSurface.cpp', 'IntersectionPoints.cpp', 'MeshBoolean.cpp', 'MeshRepair.cpp', 'TryCatchSignal.cpp', 'Triangulation.cpp']
apple_paths = ['MacUtils.mm', 'Format/ModelIO.mm']
missing = [p for p in (paths + apple_paths) if not (upstream / 'src/libslic3r' / p).is_file()]
if missing:
    raise RuntimeError(f'Unexpected upstream source list: {missing}')
sources_cmake = (
    'set(ENGINE_SOURCES\n'
    + '\n'.join('  "${LIBDIR}/libslic3r/' + p + '"' for p in dict.fromkeys(paths))
    + '\n)\nif(APPLE)\n  list(APPEND ENGINE_SOURCES\n'
    + '\n'.join('    "${LIBDIR}/libslic3r/' + p + '"' for p in apple_paths)
    + '\n  )\nendif()\n'
)
write_if_changed(destination / 'sources.cmake', sources_cmake)

utils = (upstream / 'src/libslic3r/utils.cpp').read_text().replace('#include <libproc.h>', '#include <mach-o/dyld.h>')
old = '''\tchar pathbuf[PROC_PIDPATHINFO_MAXSIZE] = { 0 };
\tif (pid == 0) pid = ::getpid();
\tint ret = proc_pidpath(pid, pathbuf, sizeof(pathbuf));
\tif (ret <= 0) return {};
\tchar* p = pathbuf;'''
new = '''    if (pid != 0 && pid != ::getpid()) return {};
    uint32_t size = 0;
    _NSGetExecutablePath(nullptr, &size);
    std::vector<char> pathbuf(size);
    if (_NSGetExecutablePath(pathbuf.data(), &size) != 0) return {};
    char* p = pathbuf.data();'''
assert old in utils
utils = utils.replace(old, new)
old = 'static std::string g_resources_dir;'
assert old in utils
new = """static std::string g_resources_dir = []() -> std::string {
#ifdef _WIN32
    boost::nowide::nowide_filesystem();
#endif
    if (const char* path = boost::nowide::getenv("MOBILE_SLICER_RESOURCES"); path && *path)
        return path;
#if defined(__linux__) && !defined(__ANDROID__)
    return "/opt/engine/resources";
#else
    return {};
#endif
}();"""
utils = utils.replace('#include <boost/filesystem/operations.hpp>', '#include <boost/filesystem/operations.hpp>\n#include <boost/nowide/cstdlib.hpp>\n#include <boost/nowide/filesystem.hpp>')
write_if_changed(destination / 'src/libslic3r/utils.cpp', utils.replace(old, new))

hollowing = (upstream / 'src/libslic3r/SLA/Hollowing.cpp').read_text()
drain = hollowing[hollowing.index('indexed_triangle_set DrainHole::to_mesh()'):hollowing.index('void hollow_mesh(')]
write_if_changed(destination / 'DrainHoles.cpp', '''#include "libslic3r/SLA/Hollowing.hpp"
#include "libslic3r/SLA/IndexedMesh.hpp"
#include "libslic3r/SLA/SupportTreeMesher.hpp"
#include "libslic3r/TriangleMeshSlicer.hpp"
#include "libslic3r/ClipperUtils.hpp"
namespace Slic3r { namespace sla {
''' + drain + '\n}}\n')

# Preserve desktop Orca/Bambu and previous mobile producer recognition.
aliases = ['OrcaSlicer', 'Orca Slicer Mobile', 'BambuStudio', 'Bambu Studio for iPad', 'Open Bamboo Slicer']
config = (upstream / 'src/libslic3r/Config.cpp').read_text()
old = 'strncmp(orcaslicer_gcode_header.c_str(), line_c, strlen(orcaslicer_gcode_header.c_str())) == 0'
extra = ''.join(f' || strncmp("; {name}", line_c, sizeof("; {name}") - 1) == 0 || strncmp("; generated by {name}", line_c, sizeof("; generated by {name}") - 1) == 0' for name in aliases)
assert old in config
write_if_changed(destination / 'src/libslic3r/Config.cpp', config.replace(old, old + extra))
processor = (upstream / 'src/libslic3r/GCode/GCodeProcessor.cpp').read_text()
old = '{ EProducer::OrcaSlicer, SLIC3R_APP_NAME },'
assert old in processor
extra = ''.join(f'\n    {{ EProducer::OrcaSlicer, "{name}" }},' for name in ['OrcaSlicer', 'Orca Slicer Mobile', 'Bambu Studio for iPad', 'Open Bamboo Slicer'])
write_if_changed(destination / 'src/libslic3r/GCode/GCodeProcessor.cpp', processor.replace(old, old + extra))
# Retain the supplemental H3C/P3C profiles' existing start-code vocabulary.
# Values use Orca's own resolved nozzle/extruder mapping; no IDs are guessed.
gcode = (upstream / 'src/libslic3r/GCode.cpp').read_text()
needle = '    this->placeholder_parser().set("initial_nozzle_id", first_nozzle_id_for_gcode_placeholder(group_result, (int) initial_extruder_id, extruder_id));'
assert needle in gcode
gcode = gcode.replace(needle, needle + '\n    this->placeholder_parser().set("initial_no_support_nozzle_id", first_nozzle_id_for_gcode_placeholder(group_result, (int) initial_non_support_extruder_id, (int) get_extruder_id(initial_non_support_extruder_id)));\n    this->placeholder_parser().set("initial_no_support_extruder_id", (int) get_extruder_id(initial_non_support_extruder_id));')
write_if_changed(destination / 'src/libslic3r/GCode.cpp', gcode)
# Port the supplemental profiles' real per-filament fin temperature definition.
bambu_config = (root/'Vendor/BambuStudio/src/libslic3r/PrintConfig.cpp').read_text()
a = bambu_config.index('    // BBS: per-filament safe hotend temperature')
b = bambu_config.index('    def          = this->add("filament_ramming_travel_time"', a)
print_config = (upstream/'src/libslic3r/PrintConfig.cpp').read_text()
needle = '    def = this->add("temperature_vitrification", coInts);'
assert needle in print_config
write_if_changed(destination/'src/libslic3r/PrintConfig.cpp', print_config.replace(needle,bambu_config[a:b]+needle))
header = (upstream/'src/libslic3r/PrintConfig.hpp').read_text()
needle = '    ((ConfigOptionInts,                temperature_vitrification))'
assert needle in header
write_if_changed(destination/'src/libslic3r/PrintConfig.hpp', header.replace(needle,'    ((ConfigOptionInts,                fins_extrude_safe_temp))\n'+needle))
preset = (upstream/'src/libslic3r/Preset.cpp').read_text()
needle = '    "temperature_vitrification", "reduce_fan_stop_start_freq"'
assert needle in preset
write_if_changed(destination/'src/libslic3r/Preset.cpp', preset.replace(needle,'    "fins_extrude_safe_temp",\n'+needle))
print(f'Prepared OrcaSlicer {commit}')
