"""The MCP provider, called directly and through the conformance check."""

from __future__ import annotations

import pytest

import anymaterial as am
from anymaterial.mcp_provider import provider

TARGET = "anymaterial.mcp_provider:provider"


@pytest.fixture
def call():
    session = provider().open({})
    yield lambda operation, /, **arguments: session.call(operation, arguments)
    session.close()


def test_conforms() -> None:
    pytest.importorskip("anyxmcp")
    from anyxmcp.check import check_target

    assert check_target("material", TARGET) == []


def test_steel_properties_equal_the_owner(call) -> None:
    result = call("steel_properties", grade="S355", thickness_m=0.02)
    direct = am.dnv_c208_steel_properties("S355", 0.02)
    assert {key: result[key] for key in direct} == direct
    assert result["sigma_yield"] == pytest.approx(346.9e6)
    assert result["fractile"] == "low"


def test_hardening_curve_sources(call) -> None:
    result = call("hardening_curve", grade="S355", thickness_m=0.02, max_plastic_strain=0.05, points=6)
    curve = am.dnv_c208_steel_curve("S355", 0.02)
    assert result["flow_stress_pa"] == pytest.approx([float(v) for v in curve.flow_stress(result["plastic_strain"])])
    named = call("hardening_curve", name="S355 (16 < t <= 40 mm)", max_plastic_strain=0.05, points=6)
    assert named["flow_stress_pa"] == pytest.approx(result["flow_stress_pa"])
    # sigma = 300 MPa + 1000 MPa * 0.01
    linear = call("hardening_curve", max_plastic_strain=0.01, points=2,
                  hardening={"kind": "linear", "sigma_yield": 300e6, "hardening_modulus": 1e9})
    assert linear["flow_stress_pa"] == [300e6, 310e6]


def test_grades_and_library_are_paged(call) -> None:
    first = call("grades", limit=2)
    assert first["total"] == len(am.available_grades()) and len(first["grades"]) == 2
    everything = call("library_list", include_user=False, limit=500)
    assert everything["total"] == len(am.builtin_library())
    page = call("library_list", include_user=False, limit=3, offset=3)
    assert page["materials"] == everything["materials"][3:6]
    got = call("library_get", name=page["materials"][0]["name"])
    assert got["material"] == am.builtin_library().get(got["material"]["name"]).to_dict()


def test_user_library_is_read_and_never_written(call, user_library) -> None:
    assert call("library_list", text="yard")["total"] == 0
    assert not user_library.exists()
    am.add_to_user_library(am.LibraryEntry(spec=am.MaterialSpec(
        name="Yard plate", constants={"elastic_modulus": 210e9, "poisson_ratio": 0.3})))
    before = user_library.read_bytes()
    listed = call("library_list", text="yard")
    assert listed["materials"][0]["origin"] == "user"
    assert call("library_list", text="yard", include_user=False)["total"] == 0
    assert user_library.read_bytes() == before
    assert not any(word in op["name"] for op in provider().operations for word in ("add", "save", "remove", "write"))
    assert all(op["effect"] == "read" for op in provider().operations)


def test_validate(call) -> None:
    good = {"name": "a", "constants": {"elastic_modulus": 210e9, "poisson_ratio": 0.3}}
    assert call("validate", material=good)["valid"] is True
    bad = dict(good, constants={"elastic_modulus": 210e9, "poisson_ratio": 0.6})
    result = call("validate", material=bad)
    assert result["valid"] is False and "Poisson" in result["error"]


@pytest.mark.parametrize("name, arguments, code", [
    ("steel_properties", {"grade": "S999", "thickness_m": 0.01}, "UNKNOWN_GRADE"),
    ("steel_properties", {"grade": "S355", "thickness_m": True}, "BAD_ARGUMENTS"),
    ("steel_properties", {"grade": "S355", "thickness_m": 0.01, "fractile": "mean"}, "BAD_ARGUMENTS"),
    ("hardening_curve", {"max_plastic_strain": 0.1, "hardening": {"kind": "linear", "sigma_yield": 1e8}},
     "BAD_ARGUMENTS"),
    ("library_get", {"name": "no such"}, "NOT_FOUND"),
])
def test_refusals(call, name, arguments, code) -> None:
    with pytest.raises(ValueError) as caught:
        call(name, **arguments)
    assert caught.value.code == code


def test_thickness_outside_the_table_is_refused(call) -> None:
    with pytest.raises(ValueError, match="outside the built-in"):
        call("steel_properties", grade="S355", thickness_m=1.0)


@pytest.mark.parametrize("name, extra", [("steel_properties", {}), ("hardening_curve", {"max_plastic_strain": 0.1})])
def test_thickness_outside_the_named_class_is_refused(call, name, extra) -> None:
    for thickness in (0.3, 0.02):
        with pytest.raises(ValueError) as caught:
            call(name, grade="S355", thickness_m=thickness, thickness_class="t <= 16", **extra)
        assert caught.value.code == "THICKNESS_OUTSIDE_CLASS"
    assert call(name, grade="S355", thickness_m=0.016, thickness_class="t <= 16", **extra)


_HILL = {"X": 3e8, "Y": 2e8, "Z": 2.5e8, "S12": 1e8, "S13": 1e8, "S23": 1e8}


def test_validate_refuses_what_the_owner_discards(call) -> None:
    isotropic = {"name": "a", "constants": {"elastic_modulus": 2e11, "poisson_ratio": 0.3}}
    orthotropic = {"name": "b", "symmetry": "orthotropic", "constants": {
        **{f"elastic_modulus_{i}": 1e10 for i in (1, 2, 3)},
        **{f"poisson_ratio_{i}": 0.1 for i in (12, 13, 23)},
        **{f"shear_modulus_{i}": 4e9 for i in (12, 13, 23)}}}
    for material, path in ((dict(isotropic, hill=_HILL), "$.material.hill"),
                           (dict(orthotropic, yield_stress=3e8), "$.material.yield_stress")):
        with pytest.raises(ValueError) as caught:
            call("validate", material=material)
        assert (caught.value.code, caught.value.path) == ("BAD_ARGUMENTS", path)
    assert call("validate", material=dict(orthotropic, hill=_HILL))["valid"]


def test_the_user_library_file_is_named_in_the_result(call, user_library) -> None:
    am.add_to_user_library(am.LibraryEntry(spec=am.MaterialSpec(
        name="Yard plate", constants={"elastic_modulus": 210e9, "poisson_ratio": 0.3})))
    assert call("library_list", text="yard")["user_library"] == str(user_library)
    assert call("library_get", name="Yard plate")["user_library"] == str(user_library)
    assert call("library_list", text="yard", include_user=False)["user_library"] is None
