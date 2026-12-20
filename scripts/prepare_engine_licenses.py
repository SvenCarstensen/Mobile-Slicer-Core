#!/usr/bin/env python3
"""Bundle exact license texts and source notices for the active Orca engine."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEPENDENCIES = {
    'Boost': ['LICENSE_1_0.txt'], 'TBB': ['LICENSE.txt'], 'Cereal': ['LICENSE'],
    'GMP': ['COPYING', 'COPYING.LESSERv3', 'COPYINGv2', 'COPYINGv3'],
    'MPFR': ['COPYING', 'COPYING.LESSER'],
    'CGAL': ['LICENSE', 'LICENSE.GPL', 'LICENSE.LGPL', 'LICENSE.BSL'],
    'Eigen': ['LICENSE', 'COPYING.README', 'COPYING.MPL2', 'COPYING.BSD', 'COPYING.MINPACK', 'COPYING.APACHE'],
    'NLopt': ['COPYING', 'COPYRIGHT'], 'libnoise': ['COPYING.txt', 'LICENSE'],
    'FREETYPE': ['LICENSE.TXT', 'docs/FTL.TXT', 'docs/GPLv2.TXT'],
    'PNG': ['LICENSE'], 'OCCT': ['LICENSE_LGPL_21.txt', 'OCCT_LGPL_EXCEPTION.txt'],
    'OpenCV': ['COPYRIGHT', 'LICENSE'], 'Assimp': ['LICENSE'],
    'JPEG': ['LICENSE.md', 'README.ijg'], 'Draco': ['LICENSE'],
}
UPSTREAM = ['qhull/COPYING.txt', 'miniz/LICENSE', 'minilzo/COPYING', 'earcut/LICENSE',
            'mcut/LICENSE.GPL.txt', 'mcut/LICENSE.txt', 'libnest2d/LICENSE.txt']
NOTICES = ['admesh/stl.h', 'clipper2/Clipper2Lib/include/clipper2/clipper.h',
           'libigl/igl/copyleft/cgal/mesh_boolean.h', 'nlohmann/json.hpp',
           'Shiny/Shiny.h', 'qoi/qoi.h', 'semver/semver.h', 'glu-libtess/src/tess.c']
sections = []

def add(path, notice=False):
    text = path.read_text(errors='strict')
    if notice:
        if text.lstrip().startswith('/*'):
            text = text[:text.index('-- About')] if path.name == 'qoi.h' else text[:text.index('*/') + 2]
        else:
            lines = []
            for line in text.splitlines():
                if line.strip() and not line.lstrip().startswith('//'): break
                lines.append(line)
            text = '\n'.join(lines)
        if not text.strip(): raise RuntimeError(f'Missing source notice: {path}')
    sections.append(str(path.relative_to(ROOT)) + '\n' + text.strip())

for component, files in DEPENDENCIES.items():
    for file in files: add(ROOT / 'Build/dependency-sources' / component / file)
for file in UPSTREAM: add(ROOT / 'Vendor/OrcaSlicer/deps_src' / file)
for file in NOTICES: add(ROOT / 'Vendor/OrcaSlicer/deps_src' / file, notice=True)
# Expat is provided by the iOS SDK; retain the upstream notice distributed by the dependency recipe.
add(ROOT / 'Vendor/BambuStudio/deps/EXPAT/expat/COPYING')
output = ROOT / 'resources/assets/licenses/Native-Dependencies.txt'
output.write_text('Native dependency licenses for Mobile Slicer\n\n' + ('\n\n' + '=' * 72 + '\n\n').join(sections) + '\n')
print(f'Bundled {len(sections)} native dependency license texts and notices.')
