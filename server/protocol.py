"""Wire format and request localization for the Mobile Slicer service."""

import json
import math
import re
import struct
import time

MIB = 1024 * 1024
MAX_METADATA = 32 * MIB
MAX_REQUEST = 256 * MIB
MAX_RESULT = 64 * MIB
MAX_OUTPUT = 256 * MIB
MAX_INPUT_FILE = 100 * MIB
MAX_MESH_TRIANGLES = (MAX_INPUT_FILE - 84) // 50  # Binary STL header and facet sizes.
SLICE_TRIANGLE_BYTES = 9 * 4
MESH_TRIANGLE_LIMIT_ERROR = f"The project exceeds {MAX_MESH_TRIANGLES:,} triangles."
MAX_OBJECTS = 2048
MAX_INPUT_FILES = 2 * MAX_OBJECTS + 1
UPLOAD_TIMEOUT = 120
CHUNK = 256 * 1024

FILE_NAME = re.compile(r"f(?:0|[1-9][0-9]{0,5})\.[a-z0-9]{1,8}\Z")
MODEL_EXTENSIONS = {"stl", "obj", "step", "stp", "amf", "svg", "3mf"}
SCENE_KEYS = {
    "id", "parentId", "volumeType", "name", "filament", "settings",
    "paint", "layerRanges", "layerProfile",
}
WORKSPACE_KEYS = {
    "schema": {"profile"},
    "compatible_presets": {"profile", "printer", "presets"},
    "validate_profile": {"profile"},
    "capture_preset": {"profile", "settings", "filament", "slot", "all"},
    "adaptive_layers": {
        "path", "profile", "settings", "objectSettings", "filament", "quality", "smooth",
    },
    "import": {"path", "ignoreTablet"},
    "project": {"profile", "objects", "settings", "tablet"},
    "preview": {"path"},
    "orient": {"path", "profile", "settings", "rotation", "overhangAngle"},
    "geometry": {
        "action", "size", "height", "text", "path", "other", "triangles", "z",
        "normal", "origin", "planeXAxis", "keepLower", "keepUpper", "layFlat",
        "connectorType", "connectorDiameter", "connectorDepth", "connectorClearance",
        "connectorPositions", "dovetailWidth", "dovetailDepth", "dovetailAngle",
        "dovetailDirection", "dovetailDepthClearance", "dovetailX", "dovetailY",
    },
    "slice": {"profile", "vertices", "options", "package", "preview"},
}
PRIMITIVES = {"cube", "sphere", "cylinder", "text"}
BOOLEANS = {"union", "difference", "intersection"}
GEOMETRY_ACTIONS = PRIMITIVES | BOOLEANS | {"simplify", "split", "cut"}
SLICE_OPTIONS = {
    "objects", "origin", "layer_height", "walls", "infill", "supports", "overrides", "layer_events",
}
MAX_LAYER_EVENTS = 256
LAYER_EVENT_COLOR = re.compile(r"#[0-9A-F]{6}\Z")


class RequestError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def _finite_number(value):
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("Non-finite JSON number")
    return number


def decode_json(data):
    return json.loads(
        data.decode("utf-8"), object_pairs_hook=_unique_pairs,
        parse_float=_finite_number, parse_constant=_finite_number,
    )


def encode_json(value):
    return json.dumps(value, ensure_ascii=True, separators=(",", ":"), allow_nan=False).encode()


def _fields(value, allowed, label):
    if not isinstance(value, dict) or value.keys() - allowed:
        raise RequestError(f"Invalid fields in {label}.")


def _records(value, label):
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_OBJECTS:
        raise RequestError(f"Invalid {label}.")
    return value


def _empty_setting(value):
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, list):
        return all(isinstance(item, str) and not item.strip() for item in value)
    return False


def check_settings(value):
    """Reject active post-processing and references to external bed assets."""
    if isinstance(value, dict):
        for key, item in value.items():
            name = key.lower()
            if name == "post_process" and not _empty_setting(item):
                raise RequestError("Post-processing scripts are disabled.")
            if name in {"bed_custom_model", "bed_custom_texture"} and not _empty_setting(item):
                raise RequestError("External bed assets are disabled.")
            check_settings(item)
    elif isinstance(value, list):
        for item in value:
            check_settings(item)


def decode_envelope(data, body_bytes, root):
    try:
        envelope = decode_json(data)
        _fields(envelope, {"request", "files"}, "job")
        entries = envelope.get("files")
        if not isinstance(entries, list) or len(entries) > MAX_INPUT_FILES:
            raise RequestError("Invalid input file list.")
        files = {}
        for entry in entries:
            _fields(entry, {"name", "size"}, "input file")
            name, size = entry.get("name"), entry.get("size")
            if not isinstance(name, str) or not FILE_NAME.fullmatch(name) or name in files:
                raise RequestError("Invalid input filename.")
            if type(size) is not int or size < 0:
                raise RequestError("Invalid input file size.")
            if size > MAX_INPUT_FILE:
                raise RequestError("Input file exceeds 100 MiB.", 413)
            files[name] = size
        if sum(files.values()) != body_bytes:
            raise RequestError("Declared files do not match Content-Length.")
        request = _localize(envelope.get("request"), files, root)
    except (UnicodeError, ValueError, RecursionError, OverflowError) as error:
        raise RequestError("Invalid UTF-8 JSON job metadata.") from error
    return request, files


def _localize(request, files, root):
    operation = request.get("operation") if isinstance(request, dict) else None
    if not isinstance(operation, str) or operation not in WORKSPACE_KEYS:
        raise RequestError("Unknown workspace operation.")
    _fields(request, WORKSPACE_KEYS[operation] | {"operation"}, "workspace request")
    check_settings(request)
    used = set()

    def file_input(container, key, extensions):
        name = container.get(key)
        if not isinstance(name, str) or name not in files or name.rsplit(".", 1)[1] not in extensions:
            raise RequestError(f"Invalid input file for {key}.")
        used.add(name)
        container[key] = str(root / "inputs" / name)
        return files[name]

    optional_profile = operation in {"schema", "project", "orient"}
    if "profile" in request or operation in {
        "slice", "capture_preset", "adaptive_layers", "compatible_presets", "validate_profile",
    }:
        if not (optional_profile and request.get("profile") == ""):
            file_input(request, "profile", {"json"})

    outputs = root / "native"
    if operation in {"adaptive_layers", "orient", "import"}:
        file_input(request, "path", MODEL_EXTENSIONS if operation == "import" else {"stl"})
        if operation == "import":
            request["directory"] = str(outputs)
    elif operation == "preview":
        file_input(request, "path", {"gcode", "gco", "g"})
        request["output"] = str(outputs / "preview.json")
    elif operation == "geometry":
        action = request.get("action")
        if not isinstance(action, str) or action not in GEOMETRY_ACTIONS:
            raise RequestError("Unknown geometry operation.")
        request["directory"] = str(outputs)
        if action not in PRIMITIVES or "path" in request:
            file_input(request, "path", {"stl"})
        if action in BOOLEANS or "other" in request:
            file_input(request, "other", {"stl"})
    elif operation == "project":
        request["path"] = str(outputs / "project.3mf")
        for item in _records(request.get("objects"), "project objects"):
            _fields(item, SCENE_KEYS | {"path", "localPath"}, "project object")
            file_input(item, "path", {"stl"})
            if "tablet" in request or "localPath" in item:
                file_input(item, "localPath", {"stl"})
        if "tablet" in request and not isinstance(request["tablet"], dict):
            raise RequestError("Invalid tablet project metadata.")
    elif operation == "slice":
        vertex_bytes = file_input(request, "vertices", {"bin"})
        triangle_count, extra_bytes = divmod(vertex_bytes, SLICE_TRIANGLE_BYTES)
        if not triangle_count or extra_bytes:
            raise RequestError("Invalid triangle buffer.")
        if triangle_count > MAX_MESH_TRIANGLES:
            raise RequestError(MESH_TRIANGLE_LIMIT_ERROR)
        for flag in ("package", "preview"):
            if flag in request and type(request[flag]) is not bool:
                raise RequestError(f"Invalid {flag} flag.")
        options = request.get("options")
        _fields(options, SLICE_OPTIONS, "slice options")
        if "layer_events" in options:
            _check_layer_events(options["layer_events"])
        if "objects" in options:
            remaining_triangles = MAX_MESH_TRIANGLES
            for item in _records(options["objects"], "slice objects"):
                _fields(item, SCENE_KEYS | {"start", "count"}, "slice object")
                start, count = item.get("start"), item.get("count")
                if (type(start) is not int or type(count) is not int or start < 0
                        or count < 1 or start + count > triangle_count):
                    raise RequestError("Invalid slice object range.")
                if count > remaining_triangles:
                    raise RequestError(MESH_TRIANGLE_LIMIT_ERROR)
                remaining_triangles -= count
    if files.keys() != used:
        raise RequestError("The job contains an unused input file.")
    return request


def _check_layer_events(events):
    if not isinstance(events, list) or not 1 <= len(events) <= MAX_LAYER_EVENTS:
        raise RequestError("Invalid layer events.")
    heights = set()
    for event in events:
        _fields(event, {"kind", "z", "color"}, "layer event")
        height = event.get("z")
        kind = event.get("kind")
        if type(height) is not int or not 0 < height <= 100_000_000 or height in heights:
            raise RequestError("Invalid layer events.")
        if kind == "filament_change":
            color = event.get("color")
            if not isinstance(color, str) or not LAYER_EVENT_COLOR.fullmatch(color):
                raise RequestError("Invalid layer events.")
        elif kind != "pause" or "color" in event:
            raise RequestError("Invalid layer events.")
        heights.add(height)


def receive_job(stream, connection, content_length, root):
    """Receive one framed job, without buffering model or G-code files in memory."""
    deadline = time.monotonic() + UPLOAD_TIMEOUT

    def chunks(size):
        while size:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RequestError("Upload timed out.", 408)
            connection.settimeout(min(remaining, 15))
            try:
                data = stream.read1(min(CHUNK, size))
            except TimeoutError as error:
                raise RequestError("Upload timed out.", 408) from error
            if not data:
                raise RequestError("Incomplete job upload.")
            size -= len(data)
            yield data

    if not 4 <= content_length <= MAX_REQUEST:
        raise RequestError("Invalid job upload size.", 413 if content_length > MAX_REQUEST else 400)
    metadata_size = struct.unpack(">I", b"".join(chunks(4)))[0]
    if metadata_size > MAX_METADATA:
        raise RequestError("Job metadata exceeds 32 MiB.", 413)
    if not 0 < metadata_size <= content_length - 4:
        raise RequestError("Invalid job metadata length.")
    request, files = decode_envelope(
        b"".join(chunks(metadata_size)), content_length - 4 - metadata_size, root,
    )
    inputs = root / "inputs"
    inputs.mkdir()
    for name, size in files.items():
        with (inputs / name).open("xb") as file:
            for data in chunks(size):
                file.write(data)
    return request
