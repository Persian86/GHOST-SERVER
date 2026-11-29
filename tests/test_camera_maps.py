from ghost_server import cameras


def st(eid, name="", **attrs):
    return {"entity_id": eid, "state": "idle", "attributes": {"friendly_name": name, **attrs}}


def test_vacuum_maps_are_not_security_cameras():
    assert cameras.is_map(st("camera.robovac_map", "RoboVac Map"))
    assert cameras.is_map(st("camera.roborock_s7_map", "Roborock S7"))
    assert cameras.is_map(st("camera.xyz", "Downstairs", calibration_points=[], vacuum_position={}))


def test_real_cameras_stay():
    for eid, name in [("camera.front_door", "Front Door"), ("camera.driveway", "Driveway"),
                      ("camera.backyard_mainstream", "Backyard"), ("camera.lounge", "Lounge Room")]:
        assert not cameras.is_map(st(eid, name))
