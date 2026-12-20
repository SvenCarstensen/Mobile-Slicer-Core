#!/usr/bin/env python3
"""Import every registered, instantiable profile from the pinned OrcaSlicer release."""
from collections import defaultdict
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import re
import subprocess

ROOT = Path(__file__).resolve().parents[1]
UPSTREAM = ROOT / 'Vendor/OrcaSlicer'
PROFILES = UPSTREAM / 'resources/profiles'
OUT = ROOT / 'resources/assets/profiles'
KINDS = ('machine', 'process', 'filament')
META = {'type','from','instantiation','setting_id','filament_id','compatible_printers','compatible_printers_condition','compatible_prints','compatible_prints_condition','description','name','inherits','include','renamed_from','alias','excluded_from'}

def read(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))

def clean(config):
    return {k:v for k,v in config.items() if k not in META}

def sequence(value):
    return value if isinstance(value,list) else [value] if value else []

def upstream_version():
    path = UPSTREAM / 'version.inc'
    match = re.search(
        r'^\s*set\(\s*SoftFever_VERSION\s+"([^"]+)"\s*\)',
        path.read_text(encoding='utf-8'),
        re.MULTILINE,
    )
    if not match:
        raise ValueError(f'Cannot read SoftFever_VERSION from {path}')
    return match.group(1)

def main():
    version = upstream_version()
    registry, registered, by_name, aliases = {}, defaultdict(list), defaultdict(list), {}
    manifests = sorted(PROFILES.glob('*.json'))
    for path in manifests:
        vendor = path.stem
        manifest = read(path)
        for kind in KINDS:
            # Templates may not be selectable, but are valid inheritance targets.
            for source in sorted((PROFILES/vendor/kind).rglob('*.json')):
                raw = read(source)
                key = (vendor,kind,raw.get('name',source.stem))
                if key in registry and registry[key] != raw:
                    raise ValueError(f'Duplicate preset: {key}')
                registry[key] = raw
                by_name[(kind,key[2])].append(key)
                aliases[(vendor,kind,source.stem)] = key
            for entry in manifest.get(kind+'_list',[]):
                raw = read(PROFILES/vendor/entry['sub_path'])
                if str(raw.get('instantiation')).lower() == 'true':
                    registered[kind].append((vendor,kind,raw['name']))

    # Preserve the previously offered Bambu machines missing from this Orca release.
    # Keep their inheritance namespace separate from Orca's similarly named templates.
    supplemental='BambuSupplement'
    bambu=ROOT/'Vendor/BambuStudio/resources/profiles/BBL'
    for kind in KINDS:
        for source in sorted((bambu/kind).rglob('*.json')):
            raw=read(source);key=(supplemental,kind,raw.get('name',source.stem))
            registry[key]=raw;by_name[(kind,key[2])].append(key);aliases[(supplemental,kind,source.stem)]=key
    missing_names={key[2] for key,raw in registry.items() if key[0]==supplemental and key[1]=='machine' and str(raw.get('instantiation')).lower()=='true'
                   and key[2] not in {k[2] for k in registered['machine']}}
    for name in sorted(missing_names):registered['machine'].append((supplemental,'machine',name))

    def locate(vendor,kind,name):
        for candidate in [(vendor,kind,name),('OrcaFilamentLibrary',kind,name)]:
            if candidate in registry: return candidate
        if (vendor,kind,name) in aliases: return aliases[(vendor,kind,name)]
        candidates = by_name[(kind,name)]
        if len(candidates)==1: return candidates[0]
        raise KeyError(f'{vendor}/{kind}: {name} ({len(candidates)} candidates)')

    @lru_cache(None)
    def resolve(key, chain=()):
        if key in chain: raise ValueError(f'Cyclic preset: {key}')
        raw=registry[key]; vendor,kind,_=key
        result=dict(resolve(locate(vendor,kind,raw['inherits']),(*chain,key))) if raw.get('inherits') else {}
        for include in sequence(raw.get('include')):
            result.update(resolve(locate(vendor,kind,include),(*chain,key)))
        result.update({k:v for k,v in raw.items() if k not in {'inherits','include'}})
        return result

    # Orca uses its own filament IDs; the Bambu protocol expects Bambu catalog IDs.
    mapping=read(UPSTREAM/'resources/printers/bambu_filament_ids.json')['filaments']
    header=ROOT/'Core/generated/BambuFilamentIds.hpp'
    header.parent.mkdir(exist_ok=True)
    rows=','.join('{'+json.dumps(k)+','+json.dumps(v['bambu_id'])+'}' for k,v in sorted(mapping.items()))
    header.write_text('// Generated from OrcaSlicer resources/printers/bambu_filament_ids.json.\n#pragma once\n#include <string>\n#include <unordered_map>\ninline std::string bs_bambu_filament_id(const std::string& id) {\n    static const std::unordered_map<std::string,std::string> ids={'+rows+'};\n    auto found=ids.find(id);return found==ids.end()?id:found->second;\n}\n')

    for key,raw in registry.items():
        if key[0]==supplemental and key[1] in ['process','filament'] and str(raw.get('instantiation')).lower()=='true':
            if missing_names.intersection(sequence(resolve(key).get('compatible_printers'))):registered[key[1]].append(key)

    OUT.mkdir(parents=True,exist_ok=True)
    legacy={'Bambu Lab P1S 0.4 nozzle':'p1s','Bambu Lab X1 Carbon 0.4 nozzle':'x1c','Bambu Lab A1 0.4 nozzle':'a1','Bambu Lab A1 mini 0.4 nozzle':'a1mini'}
    models=[]; generated=[]; ids=set(); fallbacks=[]
    for key in registered['machine']:
        vendor,_,name=key; machine=resolve(key)
        process=machine.get('default_print_profile','').split(';')[0]
        filament=sequence(machine.get('default_filament_profile'))
        try:
            process_key=locate(vendor,'process',process)
            process=process_key[2]
        except KeyError:
            normalized=process.replace('mm nozzle',' nozzle')
            matches=[k for k in registry if k[0]==vendor and k[1]=='process' and k[2].replace('mm nozzle',' nozzle')==normalized]
            if len(matches)!=1:
                # Broken upstream defaults are replaced only by presets explicitly
                # listing this exact printer/nozzle, never another machine's G-code.
                candidates=[k for k in registered['process'] if k[0]==vendor and name in sequence(resolve(k).get('compatible_printers'))]
                target=float(re.match(r'([0-9.]+)mm',process)[1]) if re.match(r'([0-9.]+)mm',process) else float(sequence(machine['nozzle_diameter'])[0])*.5
                if not candidates: raise KeyError(f'Unresolved default process: {key}: {process}')
                matches=[min(candidates,key=lambda k:(abs(float(resolve(k).get('layer_height',.2))-target), 'Standard' not in k[2], k[2]))]
            process_key=matches[0]
            corrected=process_key[2]
            fallbacks.append({'machine':name,'field':'default_print_profile','upstream':process,'value':corrected,'reason':'Repaired upstream default using an explicitly compatible preset'})
            process=corrected
        nozzle=float(str(sequence(machine['nozzle_diameter'])[0]).split(',')[0])
        selected_process=resolve(process_key)
        compatible=sequence(selected_process.get('compatible_printers'))
        layer=float(selected_process.get('layer_height',.2))
        initial=float(selected_process.get('initial_layer_print_height',.2))
        if (compatible and name not in compatible) or layer > nozzle*.8+1e-6 or initial > nozzle+1e-6:
            candidates=[k for k in registered['process'] if k[0]==vendor and name in sequence(resolve(k).get('compatible_printers'))
                        and float(resolve(k).get('layer_height',.2)) <= nozzle*.8+1e-6
                        and float(resolve(k).get('initial_layer_print_height',.2)) <= nozzle+1e-6]
            if candidates:
                replacement=min(candidates,key=lambda k:(abs(float(resolve(k).get('layer_height',.2))-min(layer,nozzle*.5)), 'Standard' not in k[2], k[2]))
                if replacement!=process_key:
                    fallbacks.append({'machine':name,'field':'default_print_profile','upstream':process,'value':replacement[2],'reason':'Default incompatible with printer/nozzle or layer dimensions'})
                    process_key=replacement;process=replacement[2]
        if not filament:
            filament=['Generic PLA @System']
            fallbacks.append({'machine':name,'field':'default_filament_profile','value':filament[0],'reason':'No upstream default'})
        try:
            filament_key=locate(vendor,'filament',filament[0])
        except KeyError:
            fallbacks.append({'machine':name,'field':'default_filament_profile','upstream':filament[0],'value':'Generic PLA @System','reason':'Upstream default not found'})
            filament=['Generic PLA @System']
            filament_key=locate('OrcaFilamentLibrary','filament',filament[0])
        material=resolve(filament_key)
        merged=clean({**resolve(process_key),**machine,**material})
        if machine.get('default_bed_type'):
            merged['curr_bed_type']=machine['default_bed_type']
        elif vendor in ['BBL','BambuSupplement']:
            merged['curr_bed_type']='Textured PEI Plate'
        bed_keys={'Cool Plate':'cool_plate_temp','Engineering Plate':'eng_plate_temp','High Temp Plate':'hot_plate_temp','Textured PEI Plate':'textured_plate_temp','Textured Cool Plate':'textured_cool_plate_temp','Supertack Plate':'supertack_plate_temp'}
        bed=merged.setdefault('curr_bed_type','Cool Plate')
        if bed in bed_keys and sequence(merged.get(bed_keys[bed])) and not any(float(x)>0 for x in sequence(merged[bed_keys[bed]])):
            supported=[label for label,key in bed_keys.items() if any(float(x)>0 for x in sequence(merged.get(key)))]
            if supported:
                merged['curr_bed_type']=supported[0]
                fallbacks.append({'machine':name,'field':'curr_bed_type','upstream':bed,'value':supported[0],'reason':'Selected a plate supported by the default material'})
        relative=str(merged.get('use_relative_e_distances','1'))=='1'
        reset=re.compile(r'^[ \t]*[gG]92[ \t]*[eE](?:0(?:\.0*)?|\.0+)[ \t]*(?:;[^\n]*)?$',re.M)
        if not relative:
            for field in ['before_layer_change_gcode','layer_change_gcode']:
                before='\n'.join(sequence(merged.get(field,'')));after=reset.sub('; Extrusion reset omitted for absolute E addressing.',before)
                if after!=before:
                    merged[field]=after
                    fallbacks.append({'machine':name,'field':field,'reason':'Removed per-layer E reset incompatible with absolute extrusion'})
        elif vendor not in ['BBL','BambuSupplement'] and merged.get('gcode_flavor','marlin') in ['marlin','marlin2']:
            if not any(reset.search('\n'.join(sequence(merged.get(field,'')))) for field in ['before_layer_change_gcode','layer_change_gcode']):
                merged['before_layer_change_gcode']='\n'.join(sequence(merged.get('before_layer_change_gcode','')))+'\nG92 E0\n'
                fallbacks.append({'machine':name,'field':'before_layer_change_gcode','reason':'Added required relative-extrusion reset for Marlin'})
        merged['filament_ids']=[material.get('filament_id','')]
        merged.setdefault('fins_extrude_safe_temp',['0'])
        merged.update(name='project_settings',version=version,print_settings_id=process,printer_settings_id=name,filament_settings_id=[filament[0]])
        source_vendor=vendor
        if vendor=='BambuSupplement':vendor='BBL'
        slug=re.sub('[^a-z0-9]+','-',name.removeprefix('Bambu Lab ').lower()).strip('-')
        identifier=legacy.get(name,slug if vendor=='BBL' else re.sub('[^a-z0-9]+','-',vendor.lower()).strip('-')+'-'+slug)
        if vendor!='BBL': identifier+='-'+hashlib.sha256(name.encode()).hexdigest()[:8]
        if identifier in ids: raise ValueError(f'Duplicate machine id: {identifier}')
        ids.add(identifier)
        (OUT/f'{identifier}.json').write_text(json.dumps(merged,ensure_ascii=False,separators=(',',':'))+'\n')
        area=machine['printable_area']
        points=[list(map(float,p.split('x'))) for p in (area.split(',') if isinstance(area,str) else area)]
        x0=min(p[0] for p in points);y0=min(p[1] for p in points)
        width=max(p[0] for p in points)-x0;depth=max(p[1] for p in points)-y0
        nozzles=machine['nozzle_diameter']
        nozzles=[part for item in sequence(nozzles) for part in str(item).split(',')]
        entry=dict(source='BambuStudio' if source_vendor=='BambuSupplement' else 'OrcaSlicer',id=identifier,name=name,model=machine['printer_model'],vendor=vendor,width=width,depth=depth,height=float(machine['printable_height']),nozzle=float(nozzles[0]),extruders=len(nozzles),process=process,filament=filament[0],layerHeight=float(merged.get('layer_height',.2)),originX=x0,originY=y0,bedShape=points,gcodeFlavor=machine.get('gcode_flavor','marlin'),bedType=merged.get('curr_bed_type','Textured PEI Plate'))
        models.append(entry)
        generated.append('  PrinterProfile('+','.join(json.dumps(entry[k]) for k in ['model','id','width','height','depth','nozzle','extruders','name','layerHeight','vendor','originX','originY','bedShape','gcodeFlavor'])+'),')

    catalogs=defaultdict(lambda:{'process':[],'filament':[]})
    for kind in ['process','filament']:
        for key in registered[kind]:
            vendor,_,name=key; config=resolve(key)
            catalogs['BBL' if vendor==supplemental else vendor][kind].append({'id':vendor+':'+kind+':'+name,'vendor':vendor,'name':name,'compatible':sequence(config.get('compatible_printers')),'condition':config.get('compatible_printers_condition',''),'printCondition':config.get('compatible_prints_condition',''),'excluded':sequence(config.get('excluded_from')),'config':{**clean(config),**({'filament_ids':[config.get('filament_id','')],'fins_extrude_safe_temp':config.get('fins_extrude_safe_temp',['0'])} if kind=='filament' else {})}})
    chunks=[]
    for vendor, presets in sorted(catalogs.items()):
        filename='presets-'+hashlib.sha256(vendor.encode()).hexdigest()[:12]+'.json'
        chunks.append(dict(vendor=vendor,path=filename,processes=len(presets['process']),filaments=len(presets['filament'])))
        (OUT/filename).write_text(json.dumps(presets,ensure_ascii=False,separators=(',',':')))
    commit=subprocess.check_output(['git','-C',str(UPSTREAM),'rev-parse','HEAD'],text=True).strip()
    sources={'engine':'OrcaSlicer','version':version,'commit':commit,'url':'https://github.com/OrcaSlicer/OrcaSlicer','counts':{kind:len(registered[kind]) for kind in KINDS},'vendors':len(manifests),'supplementalMachines':len(missing_names),'supplementalSource':{'url':'https://github.com/bambulab/BambuStudio','commit':subprocess.check_output(['git','-C',str(ROOT/'Vendor/BambuStudio'),'rev-parse','HEAD'],text=True).strip()},'machines':models,'fallbacks':fallbacks}
    (OUT/'catalog.json').write_text(json.dumps({'machines':models,'vendors':chunks},ensure_ascii=False,separators=(',',':')))
    (OUT/'sources.json').write_text(json.dumps(sources,indent=2)+'\n')
    (ROOT/'resources/lib/domain/generated_printers.dart').write_text(f"// Generated from OrcaSlicer {version} by scripts/prepare_profiles.py.\npart of 'print_settings.dart';\nconst _allPrinters = <PrinterProfile>[\n"+'\n'.join(generated)+'\n];\n')
    # Remove only obsolete generated profiles, preserving source and catalog manifests.
    retained=ids|{Path(c['path']).stem for c in chunks}|{'catalog','sources'}
    for path in OUT.glob('*.json'):
        if path.stem not in retained:path.unlink()
    print(json.dumps({k:v for k,v in sources.items() if k not in ['machines']},indent=2))

if __name__=='__main__': main()
