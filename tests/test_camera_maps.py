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
    cams = [cameras.Cam("camera.gate_fluent", "GATE", "ha"), cameras.Cam("camera.door_bell_fluent", "DOOR BELL", "ha"),
            cameras.Cam("camera.shed_fluent", "SHED", "ha")]
    assert cameras.front_door(cams) == "DOOR BELL"
    monkeypatch.setattr(door, "door_cameras", lambda: [cams[2]])
    assert cameras.front_door(cams) == "SHED"   # the admin setting wins


ROOMS = [cameras.Cam("camera.gate_fluent", "GATE", "ha", area="SHED"),
         cameras.Cam("camera.shed_fluent", "SHED", "ha", area="Workshop"),
         cameras.Cam("camera.door_bell_fluent", "DOOR BELL", "ha", area="Front Door"),
         cameras.Cam("camera.carport_fluent", "CARPORT", "ha", area="Garage"),
         cameras.Cam("camera.lawn_fluent", "LAWN SIDE", "ha", area="Orchard"),
         cameras.Cam("camera.cam_two_fluent", "Lawn Camera", "ha", area="Orchard"),
         cameras.Cam("camera.games_room_fluent", "GAMES ROOM", "ha", area="Rumpus"),
         cameras.Cam("camera.nursery_fluent", "Nursery Camera", "ha", area="Kids Room")]


def names(q):
    return [c.name for c in cameras.find(q, ROOMS)]


def test_cameras_found_by_name_or_room():
    assert names("shed") == ["SHED"]                        # its own name beats the room called SHED
    assert names("front door") == ["DOOR BELL"]            # by room
    assert names("doorbell") == ["DOOR BELL"]              # door bell / doorbell
    assert names("orchard") == ["LAWN SIDE", "Lawn Camera"]
    assert names("rumpus room") == ["GAMES ROOM"]
    assert names("workshop camera") == ["SHED"]
    assert names("car port") == ["CARPORT"]
    assert names("kids room") == ["Nursery Camera"]
    assert names("gate") == ["GATE"]
    assert len(names("all")) == len(ROOMS)
