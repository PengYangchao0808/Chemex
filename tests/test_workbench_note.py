from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from chemex import workbench_note as wn

REPO = Path(__file__).resolve().parents[2]
STATIC_CSS = REPO / "chemex" / "workbench" / "static" / "chemex-workbench-host.css"
REPO_VAULT = REPO / "03_obsidian_vault"

OLD_IFRAME = (
    '<iframe src="http://127.0.0.1:8765/" title="ChemEx 人工审核工作台" '
    'style="width: 100%; height: calc(100vh - 150px); min-height: 720px; '
    'border: 1px solid #cbd5e1; border-radius: 8px; background: #ffffff;"></iframe>'
)

LEGACY_BODY = """# ChemEx 审核工作台

> **使用方式：** 本工作台已取消口令、启动 token、Cookie 登录与解锁页。服务只监听 `127.0.0.1:8765`。
>
> **ChemDraw 粘贴：** 在 ChemDraw 复制结构后，点工作台“直接读取本机 ChemDraw 剪贴板”。
>
> 本机无口令认证，安全边界为回环监听 + 同源 Origin 校验；CLI/Skill 没有可信确认入口。

""" + OLD_IFRAME + "\n"


def _css_rules() -> list[tuple[list[str], str]]:
    css = STATIC_CSS.read_text(encoding="utf-8")
    stripped = re.sub(r"/\*.*?\*/", "", css, flags=re.DOTALL)
    rules: list[tuple[list[str], str]] = []
    for match in re.finditer(r"([^{}]+)\{([^{}]*)\}", stripped):
        selectors = [" ".join(part.split()) for part in match.group(1).split(",")]
        declarations = " ".join(match.group(2).split())
        rules.append((selectors, declarations))
    return rules


def _decl_for(rules: list[tuple[list[str], str]], selector: str) -> str:
    for selectors, declarations in rules:
        if selector in selectors:
            return declarations
    raise AssertionError(f"missing CSS rule for selector: {selector}")


def _write_note(vault: Path, text: str) -> Path:
    vault.mkdir(parents=True, exist_ok=True)
    path = vault / wn.NOTE_NAME
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def test_new_vault_creates_compact_note_snippet_and_appearance(tmp_path):
    vault = tmp_path / "vault"

    result = wn.ensure_workbench_note(vault, port=8765)

    assert result["changed"] is True
    assert result["note_created"] is True
    assert result["snippet_created"] is True
    assert result["appearance_changed"] is True
    assert result["snippet_enabled"] is True
    assert result["cssclasses"] == ["chemex-workbench-host"]
    assert result["url"] == "http://127.0.0.1:8765/"

    note_path = vault / wn.NOTE_NAME
    assert note_path.is_file()
    text = note_path.read_text(encoding="utf-8")
    assert text.startswith("---\ncssclasses:\n  - chemex-workbench-host\n---\n\n")
    assert text.endswith("\n")

    assert text.count(wn.MANAGED_START) == 1
    assert text.count(wn.MANAGED_END) == 1
    assert text.count("chemex-workbench-host") == 1
    assert text.count("chemex-workbench-embed") == 1
    assert text.count("<iframe") == 1
    assert '<iframe class="chemex-workbench-embed" src="http://127.0.0.1:8765/"' in text
    assert 'title="ChemEx 人工审核工作台"' in text

    # The template has one centered independent-open link plus a collapsed help
    # details, before the iframe and with no inline sizing or viewport units.
    assert 'class="chemex-workbench-help" align="center"' in text
    assert "独立打开工作台" in text
    assert 'href="http://127.0.0.1:8765/"' in text
    assert "<details" in text and "<summary>连接帮助</summary>" in text
    assert text.index("<details") < text.index("<iframe")
    assert text.index(wn.MANAGED_START) < text.index("chemex-workbench-help") < text.index("<iframe") < text.index(wn.MANAGED_END)
    assert "style=" not in text
    assert "100vh" not in text and "100vw" not in text and "calc(" not in text
    assert "旧" not in text  # the compact template carries no legacy troubleshooting prose

    snippet_path = vault / ".obsidian" / "snippets" / "chemex-workbench-host.css"
    assert snippet_path.is_file()
    assert snippet_path.read_bytes() == STATIC_CSS.read_bytes()
    assert str(snippet_path) == result["snippet_path"]

    appearance_path = vault / ".obsidian" / "appearance.json"
    appearance = json.loads(appearance_path.read_text(encoding="utf-8"))
    assert appearance == {"enabledCssSnippets": ["chemex-workbench-host"]}
    assert result["enabled_css_snippets"] == ["chemex-workbench-host"]


def test_second_run_is_fully_idempotent(tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    first = wn.ensure_workbench_note(vault, port=8765)
    assert first["changed"] is True
    note_path = vault / wn.NOTE_NAME
    appearance_path = vault / ".obsidian" / "appearance.json"
    snippet_path = vault / ".obsidian" / "snippets" / "chemex-workbench-host.css"
    snapshot = {path: path.read_bytes() for path in (note_path, appearance_path, snippet_path)}

    second = wn.ensure_workbench_note(vault, port=8765)

    assert second["changed"] is False
    assert second["note_changed"] is False
    assert second["snippet_changed"] is False
    assert second["appearance_changed"] is False
    assert second["note_created"] is False
    for path, data in snapshot.items():
        assert path.read_bytes() == data, f"{path.name} changed on the second run"

    text = note_path.read_text(encoding="utf-8")
    assert text.count(wn.MANAGED_START) == 1
    assert text.count(wn.MANAGED_END) == 1
    assert text.count('class="chemex-workbench-embed"') == 1
    assert text.count("chemex-workbench-host") == 1
    assert text.count("- chemex-workbench-host") == 1


def test_update_legacy_note_preserves_custom_frontmatter_body_and_cssclasses(tmp_path):
    vault = tmp_path / "vault"
    original = (
        "---\n"
        "title: 我的审核台\n"
        "author: tester\n"
        "tags:\n"
        "  - chemex\n"
        "  - custom\n"
        "cssclasses:\n"
        "  - custom-board\n"
        "custom_nested:\n"
        "  keep: true\n"
        "---\n"
        "# 自定义标题\n"
        "\n"
        "这是正文开头，保留我。\n"
        "\n"
        + OLD_IFRAME
        + "\n"
        "\n"
        "这是正文结尾，也要保留。\n"
        "\n"
        '<iframe src="https://example.com/embed" title="其他嵌入"></iframe>\n'
    )
    note_path = _write_note(vault, original)

    result = wn.ensure_workbench_note(vault, port=9123)

    assert result["note_changed"] is True and result["note_created"] is False
    text = note_path.read_text(encoding="utf-8")

    # Custom frontmatter is preserved verbatim, and both cssclasses survive
    # alongside the dedicated host class.
    for line in (
        "title: 我的审核台",
        "author: tester",
        "tags:\n  - chemex\n  - custom",
        "custom_nested:\n  keep: true",
    ):
        assert line in text
    assert "cssclasses:\n  - custom-board\n  - chemex-workbench-host\n" in text
    assert text.count("- custom-board") == 1
    assert text.count("- chemex-workbench-host") == 1

    # Custom prose is preserved, in its original order around the managed block.
    assert "# 自定义标题\n" in text
    assert "这是正文开头，保留我。" in text
    assert "这是正文结尾，也要保留。" in text
    assert (
        text.index("这是正文开头，保留我。")
        < text.index(wn.MANAGED_START)
        < text.index("这是正文结尾，也要保留。")
        < text.index("https://example.com/embed")
    )

    # The legacy iframe (and its inline viewport-unit sizing) is gone; the
    # unrelated iframe is untouched and there is exactly one workbench iframe.
    assert "旧工作台" not in text
    assert "calc(100vh" not in text
    assert "style=" not in text
    assert "http://127.0.0.1:8765" not in text
    assert text.count("<iframe") == 2
    assert text.count('class="chemex-workbench-embed"') == 1
    assert '<iframe class="chemex-workbench-embed" src="http://127.0.0.1:9123/"' in text
    assert '<iframe src="https://example.com/embed" title="其他嵌入"></iframe>' in text
    assert text.count(wn.MANAGED_START) == 1 and text.count(wn.MANAGED_END) == 1

    # A following run with the same port is a no-op.
    snapshot = text
    again = wn.ensure_workbench_note(vault, port=9123)
    assert again["changed"] is False
    assert note_path.read_text(encoding="utf-8") == snapshot


@pytest.mark.parametrize(
    ("cssclasses_yaml", "expected_fragment"),
    [
        (
            'cssclasses: [custom-alpha, "custom-beta"]',
            'cssclasses: [custom-alpha, "custom-beta", chemex-workbench-host]',
        ),
        ("cssclasses: solo", "cssclasses:\n  - solo\n  - chemex-workbench-host"),
        ("cssclasses: []", "cssclasses: [chemex-workbench-host]"),
        ("cssclasses:\n  - already", "cssclasses:\n  - already\n  - chemex-workbench-host"),
        ("cssclasses:\n- bare-zero-indent", "cssclasses:\n- bare-zero-indent\n- chemex-workbench-host"),
    ],
)
def test_existing_cssclasses_styles_are_supported(tmp_path, cssclasses_yaml, expected_fragment):
    vault = tmp_path / "vault"
    note = (
        "---\n"
        "title: Variant\n"
        + cssclasses_yaml
        + "\n"
        "keep_me: yes-please\n"
        "---\n"
        "\n"
        "自定义正文保留。\n"
        "\n"
        + OLD_IFRAME
        + "\n"
        "\n"
        "尾部保留。\n"
    )
    note_path = _write_note(vault, note)

    wn.ensure_workbench_note(vault, port=8765)
    text = note_path.read_text(encoding="utf-8")

    assert expected_fragment in text
    assert "title: Variant" in text and "keep_me: yes-please" in text
    assert "自定义正文保留。" in text and "尾部保留。" in text
    assert text.count("chemex-workbench-host") == 1
    assert text.count('class="chemex-workbench-embed"') == 1

    again = wn.ensure_workbench_note(vault, port=8765)
    assert again["changed"] is False
    assert note_path.read_text(encoding="utf-8") == text


def test_existing_host_class_is_not_duplicated(tmp_path):
    vault = tmp_path / "vault"
    note = (
        "---\n"
        "cssclasses:\n"
        "  - mine\n"
        "  - chemex-workbench-host\n"
        "---\n"
        "\n"
        + OLD_IFRAME
        + "\n"
    )
    note_path = _write_note(vault, note)

    result = wn.ensure_workbench_note(vault, port=8765)
    text = note_path.read_text(encoding="utf-8")

    assert result["note_changed"] is True
    assert text.count("chemex-workbench-host") == 1
    assert "  - mine\n  - chemex-workbench-host\n" in text
    assert text.count('class="chemex-workbench-embed"') == 1
    assert wn.ensure_workbench_note(vault, port=8765)["changed"] is False


def test_no_workbench_iframe_appends_managed_block_and_keeps_custom_body(tmp_path):
    vault = tmp_path / "vault"
    note = "---\ntitle: 手写笔记\ncssclasses:\n  - custom-only\n---\n\n我的自定义说明。\n\n第二段。\n"
    note_path = _write_note(vault, note)

    wn.ensure_workbench_note(vault, port=8765)
    text = note_path.read_text(encoding="utf-8")

    assert "title: 手写笔记" in text and "custom-only" in text
    assert "我的自定义说明。" in text and "第二段。" in text
    assert text.count('class="chemex-workbench-embed"') == 1
    assert text.count(wn.MANAGED_START) == 1
    assert text.index("第二段。") < text.index(wn.MANAGED_START)
    assert wn.ensure_workbench_note(vault, port=8765)["changed"] is False
    assert note_path.read_text(encoding="utf-8") == text


def test_replace_body_migrates_old_boilerplate_but_keeps_frontmatter(tmp_path):
    vault = tmp_path / "vault"
    note = "---\ntitle: 迁移测试\ncssclasses:\n  - legacy-extra\n---\n" + LEGACY_BODY
    note_path = _write_note(vault, note)

    result = wn.ensure_workbench_note(vault, port=8765, replace_body=True)
    text = note_path.read_text(encoding="utf-8")

    assert result["note_changed"] is True
    # Old generated long-form prose is gone.
    assert "使用方式" not in text
    assert "ChemDraw 粘贴" not in text
    assert "本机无口令认证" not in text
    assert "# ChemEx 审核工作台" not in text
    # Frontmatter (including other classes) and the compact template remain.
    assert "title: 迁移测试" in text
    assert "cssclasses:\n  - legacy-extra\n  - chemex-workbench-host\n" in text
    assert text.count("chemex-workbench-host") == 1
    assert text.count("独立打开工作台") == 1
    assert text.count('class="chemex-workbench-embed"') == 1
    assert text.count(wn.MANAGED_START) == 1
    assert len(text.splitlines()) <= 25
    assert text.startswith("---\ntitle: 迁移测试\n")

    assert wn.ensure_workbench_note(vault, port=8765)["changed"] is False
    assert note_path.read_text(encoding="utf-8") == text


def test_existing_appearance_settings_and_snippets_are_preserved(tmp_path):
    vault = tmp_path / "vault"
    obsidian = vault / ".obsidian"
    obsidian.mkdir(parents=True)
    appearance_path = obsidian / "appearance.json"
    existing = {
        "theme": "moonstone",
        "accentColor": "#123456",
        "baseFontSize": 16,
        "cssTheme": "Minimal",
        "enabledCssSnippets": ["litrxn-dashboard", "other-snippet"],
        "nested": {"keep": [1, 2, 3]},
    }
    appearance_path.write_text(json.dumps(existing, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    result = wn.ensure_workbench_note(vault, port=8765)

    loaded = json.loads(appearance_path.read_text(encoding="utf-8"))
    for key, value in existing.items():
        if key == "enabledCssSnippets":
            continue
        assert loaded[key] == value
    assert loaded["enabledCssSnippets"] == ["litrxn-dashboard", "other-snippet", "chemex-workbench-host"]
    assert result["enabled_css_snippets"] == ["litrxn-dashboard", "other-snippet", "chemex-workbench-host"]
    assert result["appearance_changed"] is True and result["appearance_created"] is False

    after_first = appearance_path.read_bytes()
    second = wn.ensure_workbench_note(vault, port=8765)
    assert second["changed"] is False
    assert second["appearance_changed"] is False
    assert appearance_path.read_bytes() == after_first


def test_invalid_appearance_is_not_clobbered_and_no_partial_writes(tmp_path):
    vault = tmp_path / "vault"
    obsidian = vault / ".obsidian"
    obsidian.mkdir(parents=True)
    appearance_path = obsidian / "appearance.json"
    appearance_path.write_text("{ this is not json", encoding="utf-8")

    with pytest.raises(wn.WorkbenchNoteError):
        wn.ensure_workbench_note(vault, port=8765)

    assert appearance_path.read_text(encoding="utf-8") == "{ this is not json"
    assert not (vault / wn.NOTE_NAME).exists()
    assert not (obsidian / "snippets" / "chemex-workbench-host.css").exists()


def test_cli_entry_point_emits_json_report(tmp_path, capsys):
    vault = tmp_path / "vault"
    vault.mkdir()

    code = wn.main(["--vault", str(vault), "--port", "9010", "--json"])

    assert code == 0
    report = json.loads(capsys.readouterr().out)
    assert report["port"] == 9010
    assert report["changed"] is True
    assert report["note_path"] == str((vault / wn.NOTE_NAME).resolve())
    assert "http://127.0.0.1:9010/" in (vault / wn.NOTE_NAME).read_text(encoding="utf-8")


def test_snippet_is_scoped_and_uses_a_flex_height_chain():
    css = STATIC_CSS.read_text(encoding="utf-8")
    rules = _css_rules()
    assert rules

    # Every selector is gated by the dedicated note class; no global readable
    # line width, global iframe rule, theme rule, or other-note leak.
    for selectors, declarations in rules:
        assert selectors and declarations
        for selector in selectors:
            assert "chemex-workbench-host" in selector
            assert selector.startswith(".markdown-preview-view.chemex-workbench-host")
            assert "litrxn-dashboard" not in selector
            assert not selector.startswith(("body", "iframe", ".el-iframe", ".markdown-preview-view "))

    # The iframe must never be sized from the viewport.
    assert not re.search(r"\d+(?:\.\d+)?v[hw]\b", css, flags=re.IGNORECASE)
    assert "calc(" not in css

    host = _decl_for(rules, ".markdown-preview-view.chemex-workbench-host")
    for needle in (
        "--file-line-width: 100% !important",
        "--file-margins: 0 16px !important",
        "padding: 0 16px !important",
        "overflow: hidden !important",
        "display: flex !important",
        "flex-direction: column !important",
        "height: 100% !important",
        "max-width: none !important",
    ):
        assert needle in host

    sizer = _decl_for(rules, ".markdown-preview-view.chemex-workbench-host .markdown-preview-sizer")
    for needle in (
        "display: flex !important",
        "flex-direction: column !important",
        "flex: 1 1 0 !important",
        "width: 100% !important",
        "max-width: none !important",
        "min-height: 0 !important",
        "height: 100% !important",
        "margin: 0 !important",
        "padding: 0 !important",
        "overflow: hidden !important",
    ):
        assert needle in sizer

    header = _decl_for(rules, ".markdown-preview-view.chemex-workbench-host .markdown-preview-sizer > .mod-header")
    assert "display: none !important" in header

    help_section = _decl_for(
        rules, ".markdown-preview-view.chemex-workbench-host .markdown-preview-sizer > div:has(> .chemex-workbench-help)"
    )
    assert "flex: 0 0 auto !important" in help_section

    # Only the wrapper that really contains the workbench iframe gets the flex
    # stage; unrelated iframes in the same note are not selected.
    stage = _decl_for(
        rules,
        ".markdown-preview-view.chemex-workbench-host .markdown-preview-sizer > .el-iframe:has(> iframe.chemex-workbench-embed)",
    )
    for needle in (
        "display: flex !important",
        "flex: 1 1 0 !important",
        "flex-direction: column !important",
        "min-height: 0 !important",
        "width: 100% !important",
        "height: auto !important",
        "overflow: hidden !important",
    ):
        assert needle in stage

    embed = _decl_for(rules, ".markdown-preview-view.chemex-workbench-host iframe.chemex-workbench-embed")
    for needle in (
        "display: block !important",
        "flex: 1 1 0 !important",
        "width: 100% !important",
        "height: 100% !important",
        "min-height: 0 !important",
        "max-height: none !important",
        "border: 1px solid",
        "border-radius: 8px !important",
    ):
        assert needle in embed

    # The only bare `.el-iframe`-like selector would leak to other embeds; make
    # sure no rule selects unrelated wrappers or iframes without the class.
    for selectors, _declarations in rules:
        for selector in selectors:
            assert not selector.endswith(" .el-iframe")
            assert selector not in {"iframe", ".el-iframe", ".markdown-preview-view"}


def test_repository_vault_is_wired_to_the_generated_note_and_snippet(tmp_path):
    note_path = REPO_VAULT / wn.NOTE_NAME
    appearance_path = REPO_VAULT / ".obsidian" / "appearance.json"
    snippet_path = REPO_VAULT / ".obsidian" / "snippets" / "chemex-workbench-host.css"
    if not note_path.exists() or not appearance_path.exists() or not snippet_path.exists():
        pytest.skip("repository vault is not present in this checkout")

    note = note_path.read_text(encoding="utf-8")
    assert note.startswith("---\ncssclasses:\n  - chemex-workbench-host\n---\n")
    assert note.count(wn.MANAGED_START) == 1 and note.count(wn.MANAGED_END) == 1
    assert note.count('class="chemex-workbench-embed"') == 1
    assert note.count("<iframe") == 1
    assert 'src="http://127.0.0.1:8765/"' in note
    assert "style=" not in note
    assert "100vh" not in note and "100vw" not in note and "calc(" not in note
    # Old generated long-form troubleshooting must be gone from the live note.
    assert "使用方式" not in note and "ChemDraw 粘贴" not in note and "本机无口令认证" not in note
    assert "独立打开工作台" in note and "<details" in note

    assert snippet_path.read_bytes() == STATIC_CSS.read_bytes()
    appearance = json.loads(appearance_path.read_text(encoding="utf-8"))
    assert "chemex-workbench-host" in appearance["enabledCssSnippets"]

    # Running the generator against a copy of the live vault must be a no-op
    # (use a copy so the test never mutates the repository vault).
    copy_vault = tmp_path / "vault"
    (copy_vault / ".obsidian" / "snippets").mkdir(parents=True)
    (copy_vault / wn.NOTE_NAME).write_bytes(note_path.read_bytes())
    (copy_vault / ".obsidian" / "appearance.json").write_bytes(appearance_path.read_bytes())
    (copy_vault / ".obsidian" / "snippets" / "chemex-workbench-host.css").write_bytes(snippet_path.read_bytes())
    report = wn.ensure_workbench_note(copy_vault, port=8765)
    assert report["changed"] is False
    assert report["note_changed"] is False
    assert report["snippet_changed"] is False
    assert report["appearance_changed"] is False
