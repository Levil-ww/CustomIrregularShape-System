"""Material ranking balances size proximity against excessive ratio differences."""
from pathlib import Path

import pytest

from shape_crop.models.request import ProductRequest
from shape_crop.services.catalog import match_material
from shape_crop.services.filename_parser import parse_filename
from shape_crop.services.workflow import resolve_request


@pytest.mark.parametrize(('target_size', 'sizes', 'expected'), [
    ('90x138', ['60x92', '93x140'], '93x140'),
    ('90x138', ['72x110.4', '93x140'], '93x140'),
    ('90x138', ['90x120', '75x115'], '75x115'),
    # At exactly 5%, size wins; just outside it, the eligible candidate wins.
    ('100x100', ['105x100', '80x80'], '105x100'),
    ('100x100', ['105.001x100', '80x80'], '80x80'),
    # Undersized candidates are excluded before ratio ranking.
    ('100x100', ['100x80', '79.5x75'], '100x80'),
])
def test_size_priority_with_ratio_limit_and_fallback(tmp_path, target_size, sizes, expected):
    for size in sizes:
        (tmp_path / f'花幔;{size}cm.jpg').touch()
    match = match_material(parse_filename(f'花幔;{target_size}cm'), tmp_path)
    assert Path(match.path).name == f'花幔;{expected}cm.jpg'


@pytest.mark.parametrize(('size', 'small', 'fallback'), [
    ('72x110.4', False, False),
    ('93x140', False, False),
    ('90x120', False, True),
])
def test_workflow_warns_without_rejecting_material(tmp_path, size, small, fallback):
    source = tmp_path / f'花幔;{size}cm.jpg'
    source.touch()
    design, detail = resolve_request(ProductRequest('花幔;90x138cm', str(tmp_path)))
    assert design.material.path == str(source)
    assert ('素材尺寸偏小' in detail) == small
    assert ('已使用兜底素材' in detail) == fallback


@pytest.mark.parametrize('size', ['60x92', '50x100', '71.9x138'])
def test_undersized_source_requires_larger_material(tmp_path, size):
    (tmp_path / f'花幔;{size}cm.jpg').touch()
    with pytest.raises(ValueError, match='素材宽、高均须达到目标尺寸的 80%'):
        resolve_request(ProductRequest('花幔;90x138cm', str(tmp_path)))


def test_enamel_prefers_adequate_material_over_small_ratio_match(tmp_path):
    small = tmp_path / '吸水皮革-定制-定制尺寸-岁月珐琅;22x46cm.jpg'
    adequate = tmp_path / '吸水皮革-定制-定制尺寸-岁月珐琅;60x100cm.jpg'
    small.touch()
    adequate.touch()
    target = parse_filename('吸水皮革-定制-定制尺寸-岁月珐琅;61x124.8cm')
    assert match_material(target, tmp_path).path == str(adequate)


def test_no_material_large_enough_does_not_silently_upscale(tmp_path):
    for size in ('22x46', '60x100'):
        (tmp_path / f'吸水皮革-定制-定制尺寸-岁月珐琅;{size}cm.jpg').touch()
    target = parse_filename('吸水皮革-定制-定制尺寸-岁月珐琅;61x164.8cm')
    with pytest.raises(ValueError, match='尺寸足够'):
        match_material(target, tmp_path)


def test_workflow_includes_exactly_five_percent_without_fallback_warning(tmp_path):
    (tmp_path / '花幔;105x100cm.jpg').touch()
    _, detail = resolve_request(ProductRequest('花幔;100x100cm', str(tmp_path)))
    assert '比例差 5.00%' in detail
    assert '已使用兜底素材' not in detail


def test_equal_candidates_use_deterministic_path_order(tmp_path):
    for folder in ('b', 'a'):
        directory = tmp_path / folder
        directory.mkdir()
        (directory / '花幔;93x140cm.jpg').touch()
    match = match_material(parse_filename('花幔;90x138cm'), tmp_path)
    assert Path(match.path).parent.name == 'a'


def test_matching_uses_dimension_overrides(tmp_path):
    for size in ('90x138', '93x140'):
        (tmp_path / f'花幔;{size}cm.jpg').touch()
    design, _ = resolve_request(ProductRequest(
        '花幔;90x138cm', str(tmp_path), width_cm=140, height_cm=93))
    assert Path(design.material.path).name == '花幔;93x140cm.jpg'


def test_material_override_has_no_automatic_match_warning():
    design, detail = resolve_request(ProductRequest(
        '花幔;90x138cm', material_override='指定素材.jpg'))
    assert design.material.path == '指定素材.jpg'
    assert detail == '使用指定素材\n素材：指定素材.jpg'


@pytest.mark.parametrize('separator', [';', '；'])
def test_standard_library_name_uses_pattern_and_dimensions_after_separator(separator):
    parsed = parse_filename(f'双面格-标准-30x100-闲叙邂逅{separator}80x140CM.jpg')
    assert parsed.pattern == '闲叙邂逅'
    assert (parsed.width_cm, parsed.height_cm) == (140, 80)


def test_encounter_does_not_choose_an_undersized_standard_or_strip(tmp_path):
    standard = tmp_path / '双面格-标准-80x100-闲叙邂逅;80x100.jpg'
    strip = tmp_path / '双面格-定制-定制尺寸-闲叙邂逅;48x200CM.jpg'
    standard.touch()
    strip.touch()
    target = parse_filename('双面格-定制-裁剪有图-闲叙邂逅;84x136cm')
    with pytest.raises(ValueError, match='尺寸足够'):
        match_material(target, tmp_path)


@pytest.mark.parametrize('pattern', ['闲叙・邂逅', '闲叙·邂逅', '闲叙.邂逅'])
def test_encounter_separator_alias_participates_in_same_catalog_group(tmp_path, pattern):
    better = tmp_path / f'双面格-定制-定制尺寸-{pattern};90x180CM.jpg'
    strip = tmp_path / '双面格-定制-定制尺寸-闲叙邂逅;48x200CM.jpg'
    better.touch()
    strip.touch()
    target = parse_filename('双面格-定制-裁剪有图-闲叙邂逅;84x136cm')
    assert match_material(target, tmp_path).path == str(better)


@pytest.mark.parametrize('target_separator', ['', '・', '·', '.', ' '])
@pytest.mark.parametrize('source_separator', ['', '・', '·', '.', ' '])
@pytest.mark.parametrize('name', ['邂逅', '青釉'])
def test_series_aliases_match_in_both_directions(tmp_path, target_separator, source_separator, name):
    source = tmp_path / f'双面格-标准-85x140-闲叙{source_separator}{name};85x140.jpg'
    source.touch()
    target = parse_filename(f'双面格-定制-裁剪有图-闲叙{target_separator}{name};84x136cm')
    match = match_material(target, tmp_path)
    assert match.path == str(source)
    assert match.source.pattern == target.pattern == f'闲叙{name}'


@pytest.mark.parametrize('separator', ['・', '·', '･', ' '])
def test_decorative_separator_is_normalized_for_other_patterns(separator):
    name = f'双面格-定制-定制尺寸-闲叙{separator}素年;85x140CM.jpg'
    parsed = parse_filename(name)
    assert parsed.pattern == '闲叙素年'
    assert parsed.stem == name[:-4], '归一化花型后仍应保留原始文件名'


@pytest.mark.parametrize('source_name',['闲叙青釉','闲叙·青釉','闲序青釉','闲序·青釉'])
@pytest.mark.parametrize('target_name',['闲叙青釉','闲叙·青釉','闲序青釉','闲序·青釉'])
def test_celadon_spelling_aliases_share_the_same_catalog_group(tmp_path,source_name,target_name):
    source=tmp_path/f'双面格-定制-定制尺寸-{source_name};85x137cm.jpg'
    source.touch()
    target_stem=f'双面格-定制-定制尺寸-{target_name};85x133cm'
    target=parse_filename(target_stem)
    assert target.pattern=='闲叙青釉'
    assert target.stem==target_stem,'输出文件名应保留用户原始写法'
    assert (target.width_cm,target.height_cm)==(133,85)
    match=match_material(target,tmp_path)
    assert match.path==str(source)
    assert match.source.pattern=='闲叙青釉'


@pytest.mark.parametrize('name', ['浅川', '素年', '燕麦'])
@pytest.mark.parametrize('source_prefix,target_prefix', [('闲序', '闲叙'), ('闲叙', '闲序')])
def test_outlined_aliases_match_and_keep_order_name(tmp_path, name, source_prefix, target_prefix):
    source = tmp_path / f'双面格-标准-80x140-{source_prefix}・{name};80x140.jpg'
    source.touch()
    stem = f'双面格-定制-裁剪有图-{target_prefix}.{name};82x136cm'
    target = parse_filename(stem)
    match = match_material(target, tmp_path)
    assert match.path == str(source)
    assert match.source.pattern == target.pattern == f'闲叙{name}'
    assert target.stem == stem


@pytest.mark.parametrize('name',['闲序素年2','闲序浅川2','闲序青釉2','闲序邂逅2'])
def test_xianxu_spelling_alias_does_not_rename_other_patterns(name):
    assert parse_filename(f'{name};85x133cm').pattern==name


@pytest.mark.parametrize('source_name', ['闲叙邂逅', '闲叙·邂逅', '闲序邂逅', '闲序·邂逅', '闲序・邂逅', '闲序.邂逅'])
@pytest.mark.parametrize('target_name', ['闲叙邂逅', '闲叙·邂逅', '闲序邂逅', '闲序·邂逅', '闲序・邂逅', '闲序.邂逅'])
def test_encounter_spelling_aliases_share_catalog_group(tmp_path, source_name, target_name):
    source = tmp_path / f'双面格-定制-定制尺寸-{source_name};80x180cm.jpg'
    source.touch()
    stem = f'双面格-定制-定制尺寸-{target_name};84x136cm'
    target = parse_filename(stem)
    match = match_material(target, tmp_path)
    assert target.pattern == match.source.pattern == '闲叙邂逅'
    assert target.stem == stem
    assert match.path == str(source)
