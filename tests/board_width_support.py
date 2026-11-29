"""Small Board routing sources and public width queries shared by unit tests."""

import io
import json
from contextlib import redirect_stdout

from plaineda.cli import main

HEADER = """schema = "plaineda/board/1"
id = "width-reading"
name = "Width reading"
units = "mm"
accuracy = 4
[logical]
schema = "plaineda/board-logical/1"
nets = [{name = "N"}, {name = "M"}]
"""
ROUTING = 'schema = "plaineda/board-routing/1"\n'
QUERY = "routing.routes[net=N].segments[index=0].width"


def route(net="N", start="[0,0]", end="[2,0]", extra="fixed=true", width=""):
    return f'''[[routes]]
net="{net}"
layer="TOP"
start={start}
width=0.2
{extra}
segments=[{{kind="line",to={end}{width}}}]
'''


def width_ownership_route(*, fixed=True, override="0.20", default="0.20"):
    return f"""[[routes]]
net="N"
layer="TOP"
start=[0,0]
width={default}
{"fixed=true" if fixed else ""}
segments=[
  {{kind="line",to=[1,0],width={override}}},
  {{kind="line",to=[2,0]}},
]
"""


def write(root, body, relationship="inline"):
    path = root / "board.toml"
    if relationship == "inline":
        body = body.replace("[[routes]]", "[[routing.routes]]")
        path.write_text(HEADER + "[routing]\n" + ROUTING + body, encoding="utf-8")
    else:
        (root / "routes.toml").write_text(ROUTING + body, encoding="utf-8")
        path.write_text(HEADER + f'[routing]\n{relationship}="routes.toml"\n', encoding="utf-8")
    return path


def invoke(path, field=QUERY, machine=True):
    with redirect_stdout(io.StringIO()) as output:
        status = main(["why", str(path), field, *(["--json"] if machine else [])])
    text = output.getvalue()
    return status, json.loads(text) if machine else text
