"""Compatibility extraction must preserve complete upstream GUI blocks."""
from pathlib import Path

import pytest

from scripts.compat import gen_tv_prosper_or_perish_encyclopedia_lateralview as merge
from scripts_engineering_department.vanilla_takeover.parse import parse


@pytest.fixture
def upstream():
    return (Path(__file__).resolve().parents[1] /
            '.eu5-base/reference_mods/3613232232/in_game/gui/encyclopedia_lateralview.gui'
            ).read_text(encoding='utf-8-sig')


FINAL_CARD_KEY = 'PP_EU_OTHER_DEVASTATION_DESC'


@pytest.mark.parametrize('padding', [0, 1200])
def test_extracts_complete_blocks_despite_upstream_line_changes(upstream, padding):
    # New sections, comments and quoted braces must not truncate the final card.
    assert f'text = "{FINAL_CARD_KEY}"' in upstream
    upstream = ('# added upstream header\n' * padding + upstream).replace(
        f'text = "{FINAL_CARD_KEY}"',
        f'text = "{FINAL_CARD_KEY}"\n'
        'raw_text = "a quoted } and {" # a commented }\n' + '\n' * padding)
    lines = upstream.splitlines()
    button = '\n'.join(merge.pp_tab_button_block(lines))
    content = '\n'.join(merge.pp_mod_content_block(lines))
    for block, kind in ((button, 'hbox'), (content, 'vbox')):
        nodes = parse(block)
        assert len(nodes) == 1 and nodes[0].key == kind
    assert 'pp_select_page' in button
    assert merge.SHARED_SET_PP in button
    assert FINAL_CARD_KEY in content
    assert 'TooltipListScrollArea' not in content
    assert merge.SHARED_HASVALUE_PP in content


def test_generated_panel_has_one_root_and_both_tabs():
    from great_projects_editor_web.services.artifacts import _validate_script

    root = Path(__file__).resolve().parents[1]
    assert merge.PP_FILE == root / '.eu5-base/reference_mods/3613232232/in_game/gui/encyclopedia_lateralview.gui'
    text = merge.generate()
    assert merge.OUT_FILE.read_text(encoding='utf-8-sig') == text
    assert merge.OUT_FILE.read_bytes().startswith(b'\xef\xbb\xbf')
    assert b'\r\n' not in merge.OUT_FILE.read_bytes()
    _validate_script(text.encode('utf-8-sig'), Path('panel.gui'))
    nodes = parse(text)
    assert len(nodes) == 1 and nodes[0].key == 'lateralview_full'
    assert merge.SHARED_HASVALUE_PP in text
    assert merge.SHARED_HASVALUE_TV in text
    assert FINAL_CARD_KEY in text


def test_missing_or_duplicate_pp_content_fails(upstream):
    with pytest.raises(RuntimeError, match='found 0'):
        merge.pp_mod_content_block(['vbox = {}'])
    with pytest.raises(RuntimeError, match='found 2'):
        merge.pp_mod_content_block((upstream + '\n' + upstream).splitlines())
