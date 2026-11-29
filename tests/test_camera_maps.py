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


def test_stream_words_come_off_camera_names():
    assert cameras.tidy("Side House Fluent") == "Side House"
    assert cameras.tidy("door bell Fluent") == "Door bell"
    assert cameras.tidy("Battery Camera Balanced") == "Battery Camera"
    assert cameras.tidy("Front Gate") == "Front Gate"
    assert cameras.tidy("Fluent") == "Fluent"


def test_front_door_camera_is_the_doorbell(monkeypatch):
    from ghost_server import door
    monkeypatch.setattr(door, "door_cameras", lambda: [])
    cams = [cameras.Cam("camera.meter_fluent", "METER", "ha"), cameras.Cam("camera.door_bell_fluent", "DOOR BELL", "ha"),
            cameras.Cam("camera.side_house_fluent", "SIDE HOUSE", "ha")]
    assert cameras.front_door(cams) == "DOOR BELL"
    monkeypatch.setattr(door, "door_cameras", lambda: [cams[2]])
    assert cameras.front_door(cams) == "SIDE HOUSE"   # the admin setting wins
