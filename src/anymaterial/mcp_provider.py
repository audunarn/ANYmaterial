"""MCP provider for ANYmaterial (domain ``material``): transport-neutral data.

Exposes the RP-C208 steel grades and properties, hardening-curve sampling, the
material library (list, get) and validation of a material description, all in SI
units.  Nothing writes: there is no operation that changes the user library.

The module describes operations as plain data for the ``anyxmcp.providers``
contract, version 1.  It imports no MCP or LLM package and no numerics until a
call needs them.
"""

from __future__ import annotations

class Refusal(ValueError):
    """A typed refusal: ``code`` is stable, ``path`` and ``details`` are optional."""

    def __init__(self, code, message, *, path=None, details=None):
        super().__init__(message)
        self.code, self.path, self.details = code, path, dict(details or {})


_TYPES = {"string": str, "boolean": bool, "object": dict, "array": (list, tuple),
          "number": (int, float), "integer": int}


def _check(value, schema, path):
    """Strict check of the schema keywords used here; a direct call gets the same refusals as the host."""

    def bad(text):
        raise Refusal("BAD_ARGUMENTS", f"{path}: {text}", path=path)

    kinds = schema.get("type")
    if kinds is not None:
        kinds = [kinds] if isinstance(kinds, str) else kinds
        if not any(isinstance(value, _TYPES[k]) and (k == "boolean" or not isinstance(value, bool)) for k in kinds):
            bad(f"must be {' or '.join(kinds)}")
    if "enum" in schema and value not in schema["enum"]:
        bad(f"must be one of {schema['enum']}")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if not -_HUGE <= value <= _HUGE:
            bad("must be a finite number")
        if value < schema.get("minimum", value) or value > schema.get("maximum", value):
            bad("is out of range")
        if "exclusiveMinimum" in schema and value <= schema["exclusiveMinimum"]:
            bad(f"must be greater than {schema['exclusiveMinimum']}")
    if isinstance(value, str) and len(value) > schema.get("maxLength", len(value)):
        bad("is too long")
    if isinstance(value, (list, tuple)):
        if len(value) < schema.get("minItems", 0) or len(value) > schema.get("maxItems", len(value)):
            bad("has the wrong number of items")
        for index, item in enumerate(value):
            _check(item, schema.get("items", {}), f"{path}[{index}]")
    if isinstance(value, dict):
        known = schema.get("properties", {})
        extra = schema.get("additionalProperties", True)
        missing = [name for name in schema.get("required", ()) if name not in value]
        if missing:
            bad(f"missing {missing}")
        for name, item in value.items():
            if name in known:
                _check(item, known[name], f"{path}.{name}")
            elif extra is False:
                bad(f"unknown field {name!r}")
            elif isinstance(extra, dict):
                _check(item, extra, f"{path}.{name}")


_HUGE = 1.7976931348623157e308


def _object(properties, required=()):
    return {"type": "object", "additionalProperties": False, "properties": properties, "required": list(required)}


def _text(description, **extra):
    return {"type": "string", "description": description, **extra}


def _number(description, **extra):
    return {"type": "number", "description": description, **extra}


def _integer(description, **extra):
    return {"type": "integer", "description": description, **extra}


def _flag(description):
    return {"type": "boolean", "description": description}


_PAGE = {
    "limit": _integer("Items returned, default 50", minimum=1, maximum=500),
    "offset": _integer("Items skipped, default 0", minimum=0),
}


def _paged(items, arguments, key):
    limit, offset = arguments.get("limit", 50), arguments.get("offset", 0)
    return {"total": len(items), "offset": offset, "limit": limit, key: items[offset:offset + limit]}


def _operation(name, effect, summary, properties, required=()):
    return {"name": name, "effect": effect, "summary": summary, "input_schema": _object(properties, required)}


class _Session:
    def __init__(self, context):
        self._context = context

    def call(self, name, arguments):
        schema = next((op["input_schema"] for op in OPERATIONS if op["name"] == name), None)
        if schema is None:
            raise Refusal("UNKNOWN_OPERATION", f"no operation {name!r}")
        _check(arguments, schema, "$")
        return getattr(self, "_do_" + name)(arguments)

    def close(self):
        pass

_GRADE = _text("RP-C208 steel grade, e.g. S355 (see operation grades)")
_THICKNESS = _number("Plate thickness, m (0.02 = 20 mm)", exclusiveMinimum=0)
_CLASS = _text("Row label from grades, e.g. '16 < t <= 40'; default 'auto' selects by thickness")
_USER = _flag("Include the user library file (read only); default true. A user entry overrides a built-in name")
_STRAIN = {"type": "array", "minItems": 2, "maxItems": 2, "items": {"type": "number"}}

_MATERIAL = _object({
    "name": _text("Material name"),
    "symmetry": _text("Elastic symmetry, default isotropic", enum=["isotropic", "orthotropic"]),
    "constants": {"type": "object", "additionalProperties": {"type": "number"}, "description":
                  "isotropic: elastic_modulus (Pa), poisson_ratio. orthotropic: elastic_modulus_1..3 (Pa), "
                  "poisson_ratio_12/13/23, shear_modulus_12/13/23 (Pa)"},
    "density": _number("kg/m3, default 0"),
    "yield_stress": _number("Pa, default 0"),
    "hardening": {"type": "object", "description": "Optional curve, see operation hardening_curve"},
    "hill": {"type": "object", "additionalProperties": {"type": "number"},
             "description": "Orthotropic yield strengths X, Y, Z, S12, S13, S23, Pa"},
}, ["name", "constants"])
_MATERIAL["description"] = "Material description in SI units"

OPERATIONS = (
    _operation("grades", "read", "List the DNV-RP-C208 steel grades and their thickness classes (mm)", dict(_PAGE)),
    _operation("steel_properties", "read", "RP-C208 low-fractile properties of a steel grade at a thickness (SI)",
               {"grade": _GRADE, "thickness_m": _THICKNESS, "thickness_class": _CLASS},
               ["grade", "thickness_m"]),
    _operation("hardening_curve", "read", "Sample flow stress (Pa) vs true plastic strain from a grade, library name or descriptor", {
        "grade": _GRADE, "thickness_m": _THICKNESS, "thickness_class": _CLASS,
        "name": _text("Library material name (instead of grade)"),
        "include_user": _USER,
        "hardening": {"type": "object", "description":
                      "Descriptor (instead of grade/name), Pa: {kind:'linear',sigma_yield,hardening_modulus} | "
                      "{kind:'piecewise_linear',points:[[eps_p,sigma],..]} | {kind:'power_law',K,n,eps_0 or sigma_yield} | "
                      "{kind:'dnv_c208_explicit',sigma_prop,sigma_yield,sigma_yield_2,eps_p_y1,eps_p_y2,K,n}"},
        "max_plastic_strain": _number("Last sampled true plastic strain (dimensionless)", exclusiveMinimum=0),
        "points": _integer("Samples from 0 to max, default 21", minimum=2, maximum=200),
    }, ["max_plastic_strain"]),
    _operation("library_list", "read", "List library materials, filtered by category, status, text or nonlinearity", {
        "category": _text("Exact category, e.g. 'structural steel' (result lists all)"),
        "status": _text("Provenance; only tabulated is a design value",
                        enum=["tabulated", "measured", "indicative", "user"]),
        "nonlinear": _flag("Only with (true) or without (false) a hardening curve"),
        "text": _text("Case-insensitive part of the name or category"),
        "include_user": _USER, **_PAGE}),
    _operation("library_get", "read", "One library material with constants (SI), provenance and hardening descriptor",
               {"name": _text("Exact name from library_list"), "include_user": _USER}, ["name"]),
    _operation("validate", "read", "Check a material description and report what is wrong; nothing is stored",
               {"material": _MATERIAL}, ["material"]),
)

_HARDENING_KEYS = {
    "dnv_c208": ({"grade", "thickness"},),
    "dnv_c208_explicit": ({"sigma_prop", "sigma_yield", "sigma_yield_2", "eps_p_y1", "eps_p_y2", "K", "n"},),
    "linear": ({"sigma_yield", "hardening_modulus"},),
    "piecewise_linear": ({"points"},),
    "power_law": ({"K", "n", "eps_0"}, {"K", "n", "sigma_yield"}),
}


def _check_hardening(descriptor, path):
    # The owner ignores unknown keys and fills some missing ones; refuse both.
    kind = descriptor.get("kind")
    if kind not in _HARDENING_KEYS:
        raise Refusal("BAD_ARGUMENTS", f"{path}.kind must be one of {sorted(_HARDENING_KEYS)}", path=f"{path}.kind")
    given = set(descriptor) - {"kind"}
    if given not in _HARDENING_KEYS[kind]:
        wanted = " or ".join(str(sorted(keys)) for keys in _HARDENING_KEYS[kind])
        raise Refusal("BAD_ARGUMENTS", f"{path}: {kind} needs exactly {wanted}, got {sorted(given)}", path=path)
    for key in given:
        if key == "points":
            schema = {"type": "array", "minItems": 2, "maxItems": 500, "items": _STRAIN}
        else:
            schema = {"type": "string"} if key == "grade" else {"type": "number"}
        _check(descriptor[key], schema, f"{path}.{key}")


def _grade(grade):
    from .library import available_grades

    known = available_grades()
    if grade.upper().replace(" ", "") not in known:
        raise Refusal("UNKNOWN_GRADE", f"no RP-C208 grade {grade!r}", path="$.grade", details={"grades": list(known)})
    return grade


def _steel_row(arguments):
    """The owner's table row; a named class must be the one the thickness falls in."""

    from .library import dnv_c208_steel_properties

    grade, thickness = _grade(arguments["grade"]), arguments["thickness_m"]
    named = arguments.get("thickness_class", "auto")
    row = dnv_c208_steel_properties(grade, thickness, thickness_class=named)
    # The owner takes a named row without looking at the thickness.
    try:
        own = dnv_c208_steel_properties(grade, thickness)["thickness_class"]
    except ValueError:
        own = None
    if row["thickness_class"] != own:
        raise Refusal("THICKNESS_OUTSIDE_CLASS", f"{row['thickness_mm']:g} mm is not in the class "
                      f"{row['thickness_class']!r} mm; omit thickness_class to select by thickness",
                      path="$.thickness_class", details={"class_of_thickness": own})
    return row


def _library(include_user):
    """The owner's library, the user file if it was read, and the names from it."""

    from .library import MaterialLibrary, library, user_library_path

    path = user_library_path()
    read = str(path) if include_user and path.is_file() else None
    names = set(MaterialLibrary.load(path).names) if read else set()
    return library(include_user=include_user), read, names


def _entry(catalogue, name):
    if name not in catalogue:
        near = [item for item in catalogue.names if name.lower() in item.lower()]
        raise Refusal("NOT_FOUND", f"no material named {name!r}", path="$.name", details={"similar": near[:10]})
    return catalogue.get(name)


class _MaterialSession(_Session):
    def _do_grades(self, arguments):
        from .library import available_grades, thickness_classes

        rows = [{"grade": grade, "thickness_classes_mm": list(thickness_classes(grade))}
                for grade in available_grades()]
        return _paged(rows, arguments, "grades")

    def _do_steel_properties(self, arguments):
        from .library import STEEL_DENSITY, STEEL_POISSON_RATIO

        raw = _steel_row(arguments)
        return {
            **raw,
            "fractile": "low",
            "conventional": {"poisson_ratio": STEEL_POISSON_RATIO, "density_kg_m3": STEEL_DENSITY,
                             "note": "not part of the RP-C208 table"},
            "units": {"E_pa, sigma_*, K": "Pa", "thickness_mm, thickness_class": "mm", "eps_p_*, n": "-"},
        }

    def _curve(self, arguments):
        from .curves import curve_from_properties
        from .spec import build_hardening_curve

        sources = [key for key in ("grade", "name", "hardening") if key in arguments]
        if len(sources) != 1:
            raise Refusal("BAD_ARGUMENTS", "give exactly one of grade, name or hardening")
        source = sources[0]
        allowed = {"grade": {"thickness_m", "thickness_class"}, "name": {"include_user"}, "hardening": set()}[source]
        stray = sorted({"thickness_m", "thickness_class", "include_user"} & set(arguments) - allowed)
        if stray:
            raise Refusal("BAD_ARGUMENTS", f"{stray} do not apply to {source}")
        if source == "grade":
            if "thickness_m" not in arguments:
                raise Refusal("BAD_ARGUMENTS", "grade needs thickness_m", path="$.thickness_m")
            row = _steel_row(arguments)
            return curve_from_properties(row), {"grade": row["grade"], "thickness_class_mm": row["thickness_class"],
                                                "source": row["source"]}
        if source == "name":
            catalogue, user_file, _ = _library(arguments.get("include_user", True))
            entry = _entry(catalogue, arguments["name"])
            curve = entry.spec.hardening_curve()
            if curve is None:
                raise Refusal("NO_HARDENING_CURVE", f"{entry.name!r} is linear elastic", path="$.name")
            return curve, {"name": entry.name, "status": entry.status, "user_library": user_file}
        _check_hardening(arguments["hardening"], "$.hardening")
        return build_hardening_curve(arguments["hardening"]), {"descriptor": dict(arguments["hardening"])}

    def _do_hardening_curve(self, arguments):
        from .plot import sample_curve

        curve, source = self._curve(arguments)
        points = arguments.get("points", 21)
        series = sample_curve(curve, "curve", max_strain=arguments["max_plastic_strain"], samples=points)
        modulus = curve.hardening_modulus(series.plastic_strain)
        return {
            **source,
            "points": points,
            "plastic_strain": list(series.plastic_strain),
            "flow_stress_pa": list(series.flow_stress),
            "hardening_modulus_pa": [float(value) for value in modulus],
            "basis": "true stress, true plastic strain",
        }

    def _do_library_list(self, arguments):
        include_user = arguments.get("include_user", True)
        catalogue, user_file, user = _library(include_user)
        found = catalogue.find(**{key: arguments[key] for key in ("category", "status", "nonlinear", "text")
                                  if key in arguments})
        rows = [{"name": entry.name, "category": entry.category, "status": entry.status,
                 "symmetry": entry.spec.symmetry, "yield_stress_pa": float(entry.spec.yield_stress),
                 "nonlinear": entry.spec.is_nonlinear, "origin": "user" if entry.name in user else "builtin"}
                for entry in found]
        return {**_paged(rows, arguments, "materials"), "categories": list(catalogue.categories),
                "include_user": include_user, "user_library": user_file}

    def _do_library_get(self, arguments):
        catalogue, user_file, user = _library(arguments.get("include_user", True))
        entry = _entry(catalogue, arguments["name"])
        return {
            "material": entry.to_dict(),
            "origin": "user" if entry.name in user else "builtin",
            "user_library": user_file,
            "is_design_value": entry.is_design_value,
            "units": {"moduli, strengths, stresses": "Pa", "density": "kg/m3", "hardening.thickness": "m"},
        }

    def _do_validate(self, arguments):
        from .spec import _REQUIRED_CONSTANTS, MaterialSpec

        material = arguments["material"]
        symmetry = material.get("symmetry", "isotropic")
        stray = sorted(set(material["constants"]) - set(_REQUIRED_CONSTANTS[symmetry]))
        if stray:
            raise Refusal("BAD_ARGUMENTS", f"unknown {symmetry} constants {stray}", path="$.material.constants")
        if "hardening" in material:
            _check_hardening(material["hardening"], "$.material.hardening")
        if "hill" in material and set(material["hill"]) != {"X", "Y", "Z", "S12", "S13", "S23"}:
            raise Refusal("BAD_ARGUMENTS", "hill needs exactly X, Y, Z, S12, S13, S23", path="$.material.hill")
        # Fields the built material of the other symmetry would silently drop.
        if "hill" in material and symmetry == "isotropic":
            raise Refusal("BAD_ARGUMENTS", "hill applies only to an orthotropic material", path="$.material.hill")
        if material.get("yield_stress") and symmetry == "orthotropic":
            raise Refusal("BAD_ARGUMENTS", "an orthotropic material does not take yield_stress; use hill",
                          path="$.material.yield_stress")
        try:
            spec = MaterialSpec.from_dict(material)
            spec.build()
        except ValueError as error:
            # The answer this operation exists to give: the owner's own message.
            return {"valid": False, "error": str(error)}
        return {"valid": True, "material": spec.to_dict()}


class _Provider:
    contract = 1
    domain = "material"
    summary = "Steel grades, hardening curves, material library and material validation (SI)"
    guide = (
        "SI units: Pa, m, kg/m3; thickness class labels are in mm. grades -> steel_properties -> "
        "hardening_curve for RP-C208 steel (low fractile only; a thickness outside the table is refused). "
        "library_list -> library_get for other materials; only status 'tabulated' is a design value, "
        "'measured' is a test mean and 'indicative' a typical figure. The library includes the user's own "
        "file (set by the user, may be outside the roots, named as user_library) unless include_user is "
        "false. validate checks a description. Nothing is written."
    )
    operations = OPERATIONS

    def __init__(self):
        from . import __version__

        self.version = __version__

    def open(self, context):
        return _MaterialSession(context)


def provider():
    return _Provider()
