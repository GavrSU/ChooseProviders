from __future__ import annotations

import json

import pytest

from chooseproviders import opencode
from chooseproviders.opencode import Document, find_config, parse_jsonc, replace_member


def test_parse_plain_json():
    assert parse_jsonc('{"a": 1}') == {"a": 1}


def test_parse_line_comments():
    text = """
    {
      // комментарий
      "a": 1, // после значения
      "b": {"c": 2}
    }
    """
    assert parse_jsonc(text) == {"a": 1, "b": {"c": 2}}


def test_parse_block_comments_and_trailing_commas():
    text = """
    {
      /* блок
         комментарий */
      "a": [1, 2, 3,],
      "b": {"c": 2,},
    }
    """
    assert parse_jsonc(text) == {"a": [1, 2, 3], "b": {"c": 2}}


def test_comment_like_text_inside_strings():
    text = '{"url": "https://example.com/a//b", "note": "/* не комментарий */"}'
    assert parse_jsonc(text) == {"url": "https://example.com/a//b", "note": "/* не комментарий */"}


def test_escaped_quote_in_string():
    text = '{"a": "quote \\" // not comment"}'
    assert parse_jsonc(text) == {"a": 'quote " // not comment'}


def test_bom_is_tolerated():
    assert parse_jsonc("\ufeff{\"a\": 1}") == {"a": 1}


def test_replace_member_keeps_rest_of_file():
    text = """{
  // важный комментарий
  "model": "routerai/deepseek",
  "providers": {
    "old": {"name": "Old"}
  },
  "mcp": {"x": 1}
}
"""
    new_text = replace_member(text, "providers", {"new": {"name": "New"}})
    assert "// важный комментарий" in new_text
    assert '"model": "routerai/deepseek"' in new_text
    assert '"mcp": {"x": 1}' in new_text
    assert parse_jsonc(new_text)["providers"] == {"new": {"name": "New"}}
    assert "old" not in new_text


def test_replace_member_keeps_trailing_comma_and_comments_after():
    text = """{
  "providers": {"a": 1}, // провайдеры
  "mcp": {}
}
"""
    new_text = replace_member(text, "providers", {"b": 2})
    assert "// провайдеры" in new_text
    assert parse_jsonc(new_text)["providers"] == {"b": 2}


def test_insert_member_when_absent():
    text = """{
  "model": "x"
}
"""
    new_text = replace_member(text, "providers", {"a": {"name": "A"}})
    assert json.loads(new_text) == {"model": "x", "providers": {"a": {"name": "A"}}}


def test_insert_member_with_trailing_comma():
    text = """{
  "model": "x",
}
"""
    new_text = replace_member(text, "providers", {"a": 1})
    assert json.loads(new_text)["providers"] == {"a": 1}


def test_insert_into_empty_object():
    assert json.loads(replace_member("{}", "providers", {"a": 1})) == {"providers": {"a": 1}}
    assert json.loads(replace_member("{\n}\n", "providers", {"a": 1})) == {"providers": {"a": 1}}


def test_insert_keeps_comment_before_closing_brace():
    text = '{ "model": "x"\n  // конец\n}\n'
    new_text = replace_member(text, "providers", {"a": 1})
    assert "// конец" in new_text
    assert parse_jsonc(new_text)["providers"] == {"a": 1}


def test_insert_preserves_crlf():
    text = '{\r\n  "model": "x"\r\n}\r\n'
    new_text = replace_member(text, "providers", {"a": 1})
    assert "\r\n" in new_text
    assert "\n" not in new_text.replace("\r\n", "")
    assert json.loads(new_text)["providers"] == {"a": 1}


def test_replace_uses_file_indent():
    text = '{\n    "providers": {\n        "old": {}\n    }\n}\n'
    new_text = replace_member(text, "providers", {"a": {"b": 1}})
    assert '\n        "a"' in new_text
    assert json.loads(new_text)["providers"] == {"a": {"b": 1}}


def test_missing_file_document(tmp_path):
    doc = Document.load(tmp_path / "opencode.jsonc")
    assert not doc.exists
    assert doc.providers == {}
    assert doc.error is None


def test_broken_json_is_reported_and_not_written(tmp_path):
    path = tmp_path / "opencode.json"
    path.write_text('{"providers": {', encoding="utf-8")
    doc = Document.load(path)
    assert doc.error
    with pytest.raises(ValueError):
        doc.save({"a": {}})
    assert path.read_text(encoding="utf-8") == '{"providers": {'


def test_save_creates_file_with_schema(tmp_path):
    path = tmp_path / "sub" / "opencode.jsonc"
    doc = Document.load(path)
    saved = doc.save({"a": {"name": "A"}})
    assert saved.exists and not saved.error
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["$schema"] == opencode.SCHEMA_URL
    assert data["providers"] == {"a": {"name": "A"}}


def test_save_creates_backup_and_preserves_other_keys(tmp_path):
    path = tmp_path / "opencode.jsonc"
    path.write_text('{\n  // заметка\n  "model": "x",\n  "providers": {"a": 1}\n}\n', encoding="utf-8")
    doc = Document.load(path)
    saved = doc.save({"b": {"name": "B"}})

    text = path.read_text(encoding="utf-8")
    assert "// заметка" in text
    assert parse_jsonc(text)["model"] == "x"
    assert saved.providers == {"b": {"name": "B"}}
    backup = path.with_name(path.name + ".bak")
    assert backup.exists()
    assert parse_jsonc(backup.read_text(encoding="utf-8"))["providers"] == {"a": 1}
    assert not path.with_name(path.name + ".tmp").exists()


def test_empty_file_is_treated_as_missing(tmp_path):
    path = tmp_path / "opencode.json"
    path.write_text("   \n", encoding="utf-8")
    doc = Document.load(path)
    assert not doc.exists
    saved = doc.save({"a": 1})
    assert saved.providers == {"a": 1}


def test_bom_roundtrip(tmp_path):
    path = tmp_path / "opencode.json"
    path.write_bytes(b"\xef\xbb\xbf" + b'{"providers": {"a": 1}}')
    doc = Document.load(path)
    assert doc.bom
    doc.save({"b": 2})
    raw = path.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")
    assert json.loads(raw.decode("utf-8-sig"))["providers"] == {"b": 2}


def test_find_config_prefers_env(monkeypatch, tmp_path):
    target = tmp_path / "custom.jsonc"
    monkeypatch.setenv("OPENCODE_CONFIG", str(target))
    assert find_config() == target


def test_find_config_prefers_existing_jsonc(tmp_path):
    home = tmp_path
    base = home / ".config" / "opencode"
    base.mkdir(parents=True)
    (base / "opencode.json").write_text("{}", encoding="utf-8")
    assert find_config("", home).name == "opencode.json"
    (base / "opencode.jsonc").write_text("{}", encoding="utf-8")
    assert find_config("", home).name == "opencode.jsonc"


def test_find_config_default_when_nothing_exists(tmp_path):
    assert find_config("", tmp_path).name == "opencode.jsonc"


def test_override_wins(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENCODE_CONFIG", str(tmp_path / "env.jsonc"))
    assert find_config(str(tmp_path / "manual.json")).name == "manual.json"


def test_model_helpers():
    model = {
        "name": "M",
        "body": {"provider": {"only": ["pearl-research"]}},
        "limit": {"context": 1000, "output": 100},
        "cost": {"input": 1.5, "output": 3, "cache_write": 9},
    }
    assert opencode.model_pin(model) == ["pearl-research"]
    assert opencode.limit_value(model, "context") == 1000
    assert opencode.cost_value(model, "input") == 1.5
    assert opencode.cost_value(model, "cache_read") is None

    opencode.set_cost(model, 2.0, 4.0, None)
    assert model["cost"] == {"input": 2.0, "output": 4.0, "cache_write": 9}

    opencode.set_limit(model, 2000, None)
    assert model["limit"] == {"context": 2000}
    opencode.set_limit(model, None, None)
    assert "limit" not in model


def test_clean_provider_drops_empty_sections():
    cleaned = opencode.clean_provider({"name": "A", "settings": {}, "models": {}})
    assert cleaned == {"name": "A"}


def test_model_limit_map_reads_limits(tmp_path):
    path = tmp_path / "opencode.jsonc"
    path.write_text(
        json.dumps(
            {
                "providers": {
                    "routerai": {
                        "name": "RouterAI",
                        "models": {
                            "deepseek/x": {"limit": {"context": 128000, "output": 8192}},
                            "no-limits": {"name": "N"},
                        },
                    },
                    "other": {"models": {"deepseek/x": {"limit": {"context": 64000}}}},
                }
            }
        ),
        encoding="utf-8",
    )
    mapping = opencode.model_limit_map(path)
    assert mapping["routerai:deepseek/x"] == (128000, 8192)
    assert mapping["other:deepseek/x"] == (64000, None)
    assert "routerai:no-limits" not in mapping


def test_model_limit_map_missing_file(tmp_path):
    assert opencode.model_limit_map(tmp_path / "missing.jsonc") == {}


def test_limits_for_prefers_exact_key():
    mapping = {"routerai:deepseek/x": (128000, 8192), "other:y": (1000, 100)}
    assert opencode.limits_for(mapping, "routerai:deepseek/x") == (128000, 8192)
    assert opencode.limits_for(mapping, "unknown:deepseek/x") == (128000, 8192)
    assert opencode.limits_for(mapping, "unknown:z") is None


def test_limits_for_ambiguous_model_id():
    mapping = {"one:x": (1000, 100), "two:x": (2000, 200)}
    assert opencode.limits_for(mapping, "three:x") is None


def test_find_model_entry_exact_and_loose():
    model_x = {"name": "X"}
    model_y = {"name": "Y"}
    providers = {
        "routerai": {"models": {"deepseek/x": model_x}},
        "other": {"models": {"deepseek/y": model_y}},
    }
    assert opencode.find_model_entry(providers, "routerai:deepseek/x") == (
        "routerai",
        model_x,
    )
    assert opencode.find_model_entry(providers, "unknown:deepseek/y") == ("other", model_y)


def test_find_model_entry_ambiguous():
    providers = {"one": {"models": {"x": {}}}, "two": {"models": {"x": {}}}}
    assert opencode.find_model_entry(providers, "three:x") is None
    assert opencode.find_model_entry(providers, "one:x")[0] == "one"


def test_apply_limits_writes_limits_and_keeps_file(tmp_path):
    path = tmp_path / "opencode.jsonc"
    path.write_text(
        """{
  // важный комментарий
  "model": "routerai/deepseek/x",
  "providers": {
    "routerai": {
      "name": "RouterAI",
      "models": {
        "deepseek/x": {"name": "X", "limit": {"context": 100000}}
      }
    }
  }
}
""",
        encoding="utf-8",
    )

    saved = opencode.apply_limits(path, "routerai:deepseek/x", 380000, 64000)

    assert saved == path
    text = path.read_text(encoding="utf-8")
    assert "// важный комментарий" in text
    data = opencode.parse_jsonc(text)
    assert data["model"] == "routerai/deepseek/x"
    model = data["providers"]["routerai"]["models"]["deepseek/x"]
    assert model["limit"] == {"context": 380000, "output": 64000}


def test_apply_limits_reports_unknown_model(tmp_path):
    path = tmp_path / "opencode.jsonc"
    path.write_text('{"providers": {}}', encoding="utf-8")
    with pytest.raises(ValueError, match="не найдена"):
        opencode.apply_limits(path, "routerai:deepseek/x", 1, 1)


def test_apply_limits_missing_file(tmp_path):
    with pytest.raises(ValueError, match="не найден"):
        opencode.apply_limits(tmp_path / "missing.jsonc", "routerai:x", 1, 1)


def test_slug_matches_routerai_provider_ids():
    assert opencode.slug("Pearl Research") == "pearl-research"
    assert opencode.slug("Particle AI") == "particle-ai"
    assert opencode.slug("Wafer") == "wafer"


def test_apply_pin_sets_body_provider_only(tmp_path):
    path = tmp_path / "opencode.jsonc"
    path.write_text(
        json.dumps(
            {
                "providers": {
                    "routerai": {
                        "models": {
                            "deepseek/x": {
                                "body": {
                                    "provider": {"only": ["old"]},
                                    "temperature": 0.2,
                                }
                            }
                        }
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    opencode.apply_pin(path, "routerai:deepseek/x", "Pearl Research")

    model = opencode.Document.load(path).providers["routerai"]["models"]["deepseek/x"]
    assert model["body"]["provider"]["only"] == ["pearl-research"]
    assert model["body"]["temperature"] == 0.2
def test_real_config_prefers_standard_path(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENCODE_CONFIG", raising=False)
    standard = tmp_path / ".config" / "opencode" / "opencode.jsonc"
    standard.parent.mkdir(parents=True)
    standard.write_text("{}", encoding="utf-8")
    stale = tmp_path / "old" / "oc.jsonc"
    stale.parent.mkdir(parents=True)
    stale.write_text("{}", encoding="utf-8")
    assert opencode.real_config_path(str(stale), home=tmp_path) == standard
