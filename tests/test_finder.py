"""自动找候选：规则筛选、排名、取消与超时。

真实走卷的部分（找文件、查簇映射）在这里用替身：``_last_end`` 换成脚本化的
布局表，目录遍历用的是真 tmp 目录。这样筛/排/停的逻辑能被完整覆盖，且不依赖
测试机当前的盘上布局。
"""

from __future__ import annotations

import os

import pytest

from endingdisk.contract.models import Candidate, FindRules, VolumeInfo
from endingdisk.core import finder
from endingdisk.core.finder import PRESETS, find_candidates, window_of


def make_volume(
    total_clusters: int = 1000, cluster_size: int = 4096, mount: str = "X:\\"
) -> VolumeInfo:
    return VolumeInfo(
        mount_point=mount,
        device_path="\\\\.\\X:",
        label="测试卷",
        filesystem="NTFS",
        cluster_size=cluster_size,
        total_clusters=total_clusters,
        free_clusters=total_clusters // 2,
    )


@pytest.fixture()
def tree(tmp_path):
    """三层目录 + 几个大小不同的文件；返回 ``{名字: 路径}``。"""
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "deep").mkdir()
    paths = {}
    for name, size in (
        ("big_tail.bin", 8 * 1024),
        ("big_far.bin", 8 * 1024),
        ("big_nested.bin", 4 * 1024),
        ("small_tail.bin", 128),
    ):
        target = tmp_path / "sub" / "deep" / name
        with open(target, "wb") as handle:
            handle.truncate(size)
        paths[name] = str(target)
    return paths


def test_presets_are_ordered_and_valid():
    """三档必须真的不同，而且都在合法范围内。"""
    loose, normal, strict = PRESETS["loose"], PRESETS["normal"], PRESETS["strict"]
    assert loose.min_size_bytes < normal.min_size_bytes < strict.min_size_bytes
    assert loose.tail_percent > normal.tail_percent > strict.tail_percent
    for rules in PRESETS.values():
        assert 0 < rules.tail_percent <= 100


def test_rules_reject_nonsense():
    with pytest.raises(ValueError):
        FindRules(min_size_bytes=-1, tail_percent=10)
    with pytest.raises(ValueError):
        FindRules(min_size_bytes=0, tail_percent=0)
    with pytest.raises(ValueError):
        FindRules(min_size_bytes=0, tail_percent=101)
    with pytest.raises(ValueError):
        FindRules(min_size_bytes=0, tail_percent=10, max_candidates=0)


def test_window_of_matches_percentage():
    volume = make_volume(total_clusters=4000)
    window = window_of(volume, FindRules(min_size_bytes=0, tail_percent=25))
    assert window.length == 1000 and window.end == 4000


def test_find_keeps_only_big_files_whose_tail_is_inside_the_window(monkeypatch, tree, tmp_path):
    """两道筛子：大小门槛 + 最后一段必须落在尾区。"""
    volume = make_volume(total_clusters=1000, mount=str(tmp_path))
    # 尾区 12.5% → 最后 125 簇，即 [875, 1000)
    layouts = {
        tree["big_tail.bin"]: (990, 2),     # 尾区内 → 收
        tree["big_far.bin"]: (800, 1),      # 尾区外 → 丢（距离超规则）
        tree["big_nested.bin"]: (1000, 3),  # 贴着卷尾 → 收
        tree["small_tail.bin"]: (999, 1),   # 太小 → 丢
    }
    monkeypatch.setattr(finder, "_last_end", lambda path: layouts.get(path))
    result = find_candidates(
        volume, FindRules(min_size_bytes=1024, tail_percent=12.5), time_limit_s=30
    )
    kept = {os.path.basename(c.path) for c in result.candidates}
    assert kept == {"big_tail.bin", "big_nested.bin"}
    assert result.complete is True
    assert result.big_files == 3, "统计的是过了大小门槛的数量"
    assert result.files_seen == 4


def test_find_ranks_by_score_then_distance(monkeypatch, tree, tmp_path):
    """排名口径：大小 ÷ 距离，距离相同再看谁更大。"""
    volume = make_volume(total_clusters=1000, mount=str(tmp_path))
    layouts = {
        tree["big_tail.bin"]: (1000, 1),    # 距离 0，8 KiB
        tree["big_nested.bin"]: (999, 1),   # 距离 1 簇
        tree["big_far.bin"]: (876, 1),      # 距离 124 簇（刚好在尾区边界内）
    }
    monkeypatch.setattr(finder, "_last_end", lambda path: layouts[path])
    result = find_candidates(
        volume, FindRules(min_size_bytes=1024, tail_percent=12.5), time_limit_s=30
    )
    order = [os.path.basename(c.path) for c in result.candidates]
    assert order[0] == "big_tail.bin", "贴着卷尾的必须排第一"
    assert order[-1] == "big_far.bin", "搬得最远的那个必须排最后"
    scores = [c.score for c in result.candidates]
    assert scores == sorted(scores, reverse=True)


def test_find_stops_when_cancelled(monkeypatch, tree, tmp_path):
    volume = make_volume(total_clusters=1000, mount=str(tmp_path))
    monkeypatch.setattr(finder, "_last_end", lambda path: (1000, 1))
    result = find_candidates(
        volume,
        FindRules(min_size_bytes=1024, tail_percent=12.5),
        should_cancel=lambda: True,
        time_limit_s=30,
    )
    assert result.complete is False
    assert "取消" in result.note
    assert result.candidates == ()


def test_find_respects_time_limit(monkeypatch, tree, tmp_path):
    volume = make_volume(total_clusters=1000, mount=str(tmp_path))
    monkeypatch.setattr(finder, "_last_end", lambda path: (1000, 1))
    result = find_candidates(
        volume, FindRules(min_size_bytes=1024, tail_percent=12.5), time_limit_s=0.0
    )
    assert result.complete is False
    assert "秒" in result.note


def test_find_respects_candidate_cap(monkeypatch, tree, tmp_path):
    volume = make_volume(total_clusters=1000, mount=str(tmp_path))
    monkeypatch.setattr(finder, "_last_end", lambda path: (1000, 1))
    result = find_candidates(
        volume,
        FindRules(min_size_bytes=1024, tail_percent=12.5, max_candidates=1),
        time_limit_s=30,
    )
    assert len(result.candidates) == 1


def test_unreadable_layout_is_skipped(monkeypatch, tree, tmp_path):
    """查不到布局（被独占、非 NTFS）就当没看见，不能让整轮扫描失败。"""
    volume = make_volume(total_clusters=1000, mount=str(tmp_path))
    monkeypatch.setattr(finder, "_last_end", lambda path: None)
    result = find_candidates(
        volume, FindRules(min_size_bytes=1024, tail_percent=12.5), time_limit_s=30
    )
    assert result.candidates == ()
    assert result.big_files == 3


def test_candidate_distance_bytes():
    assert Candidate("p", 8, 1, 16, 1.0).distance_bytes(4096) == 16 * 4096
