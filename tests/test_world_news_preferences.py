"""Check the shipped news/CMF boundary for every completion and expansion event."""
from pathlib import Path

from test_wonder_priority_proposals import child, contains, source_blocks

ROOT = Path(__file__).resolve().parents[1]
SETTING = "flag:tv_ed__broadcast_news"
DISABLE = "tv_engineering_department_disable_world_news_effect"


def test_news_preference_is_personal_and_defaults_on():
    effects = source_blocks('common/scripted_effects/tv_engineering_department_cmm_effects.txt')
    registration = child(effects['tv_engineering_department_register_cmf_mod_effect'],
                         'cmm_register_bool_setting').children
    assert child(registration, 'setting_id').value == 'broadcast_news'
    assert child(registration, 'default_value').value == '1'
    assert child(registration, 'mod_id').value == 'tv_ed'
    assert not contains(effects[DISABLE], 'add_to_global_variable_map')
    description = child(effects[DISABLE], 'custom_description').children
    assert child(description, 'text').value == 'tv_engineering_department_world_news_disabled_text'
    writes = child(description, 'hidden_effect').children
    assert [node.key for node in writes] == ['remove_from_variable_map', 'add_to_variable_map']
    for operation in writes:
        assert child(operation.children, 'name').value == 'cmm'
        assert child(operation.children, 'key').value == SETTING
    assert child(writes[-1].children, 'value').value == '0'


def test_every_completion_and_expansion_news_offers_the_same_opt_out():
    events = source_blocks('events/tv_wonder_finalization_events.txt')
    news = [body for body in events.values()
            if contains(body, 'title', 'tv_engineering_department.600.t')]
    assert len(news) == 390
    for body in news:
        options = [node.children for node in body if node.key == 'option']
        assert len(options) == 2
        assert child(options[0], 'name').value == 'tv_engineering_department.600.a'
        assert child(options[1], 'name').value == 'tv_engineering_department.600.b'
        assert child(options[1], DISABLE).value == 'yes'


def test_every_news_broadcast_checks_recipient_preference_before_both_branches():
    effects = source_blocks('common/scripted_effects/tv_wonder_finalization_effects.txt')
    broadcasts = [body for body in effects.values()
                  if contains(body, 'save_scope_as', 'tv_wonder_builder_country')]
    assert len(broadcasts) == 195
    for body in broadcasts:
        recipients = child(body, 'every_country').children
        guarded = child(child(recipients, 'limit').children, 'trigger_if').children
        key = child(child(guarded, 'limit').children, 'is_key_in_variable_map').children
        assert child(key, 'name').value == 'cmm'
        assert child(key, 'target').value == SETTING
        value = child(guarded, 'variable_map(cmm|flag:tv_ed__broadcast_news)')
        assert (value.op, value.value) == ('>=', '1')
        assert not contains(guarded, 'scope:tv_wonder_builder_country')
        assert len([node for node in recipients if node.key in ('if', 'else')]) == 2


def test_disabled_custom_description_has_all_perspectives_and_red_chinese_text():
    registry = source_blocks('common/effect_localization/tv_engineering_department_effects.txt')
    mapping = registry['tv_engineering_department_world_news_disabled_text']
    for perspective in ('none', 'global', 'first', 'third'):
        assert child(mapping, perspective).value == 'TV_WORLD_NEWS_DISABLED'
    paths = list((ROOT / 'src/main_menu/localization').glob('*/tv_engineering_department_cmm_l_*.yml'))
    assert len(paths) == 11
    for path in paths:
        assert path.read_bytes().startswith(b'\xef\xbb\xbf')
        assert 'TV_WORLD_NEWS_DISABLED:0 "#R ' in path.read_text(encoding='utf-8-sig')
    chinese = ROOT / 'src/main_menu/localization/simp_chinese/tv_engineering_department_cmm_l_simp_chinese.yml'
    assert 'TV_WORLD_NEWS_DISABLED:0 "#R 世界新闻将不再播报#!"' in chinese.read_text(encoding='utf-8-sig')
