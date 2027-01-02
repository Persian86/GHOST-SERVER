"""The admin page's Save sends only what was changed on it, so a page left open can't undo a change made elsewhere."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

PAGE = (Path(__file__).parents[1] / "ghost_server/static/admin.html").read_text(encoding="utf-8")


def part(start: str) -> str:
    i = PAGE.index(start)
    return PAGE[i:PAGE.index("\n}\n", i) + 3]


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_save_sends_only_what_changed():
    js = """
const els = [{dataset: {k: "camera"}, type: "text", value: ""}, {dataset: {k: "watch"}, type: "checkbox", checked: false}, {dataset: {k: "city"}, type: "text", value: ""}];
const document = {querySelectorAll: () => els, getElementById: () => null}, $ = () => ({classList: {add() {}}});
let formFilled, dirty, data = {settings: {camera: "", watch: false, city: "A"}}; const sent = [];
const markDirty = () => {}, setTimeout = () => {}, esc = x => x;
const api = async (p, o) => { sent.push(JSON.parse(o.body)); return {settings: {camera: "set elsewhere", watch: true, city: "A"}}; };
""" + re.search(r"const shown = .*\nconst settingOf = .*\n", PAGE)[0] + part("function fillForm()") + part("async function saveSettings()") + """
(async () => { fillForm(); els[1].checked = true; await saveSettings(); els[2].value = "B"; await saveSettings(); console.log(JSON.stringify(sent)); })();
"""
    out = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=20)
    assert json.loads(out.stdout or "null") == [{"watch": True}, {"city": "B"}], out.stderr
