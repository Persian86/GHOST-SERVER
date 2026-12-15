from ghost_server import voices


def test_prints_are_tied_to_the_model_file():
    assert voices.MODEL_TAG == f"{voices.MODEL}@{voices.MODEL_SHA[:12]}"
    assert voices.MODEL_TAG != voices.MODEL
