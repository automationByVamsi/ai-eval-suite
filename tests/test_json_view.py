import json
import re

from src.reporting.json_view import json_block, parse_json


def test_parse_json_reads_json_text_only():
    assert parse_json('{"a": 1}') == {"a": 1} and parse_json("[1]") == [1]
    assert parse_json("plain answer") is None and parse_json("{not json") is None and parse_json(3) is None


def test_block_keeps_data_intact_and_cannot_close_its_script_tag():
    value = {"text": "</script><script>alert(1)</script>", "note": "<!-- x -->", "n": [1, 2]}
    block = json_block(value)
    assert block.count("</script>") == 1                       # only the real closing tag
    data = re.search(r'<script type="application/json" id="(jv\d+)">(.*)</script>', block, re.S)
    assert json.loads(data.group(2)) == value
    assert f'data-src="{data.group(1)}"' in block
