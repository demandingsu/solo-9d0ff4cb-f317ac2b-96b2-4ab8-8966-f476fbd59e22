"""裂纹接续与报工的端到端测试（TestClient + 独立临时库）。"""

from __future__ import annotations

import sys

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("TILE_DB_PATH", str(tmp_path / "test.db"))
    for name in list(sys.modules):
        if name == "app" or name.startswith("app."):
            del sys.modules[name]
    from app import database, main

    database.init_db()
    with TestClient(main.app) as c:
        yield c


def _fit(tile_a, edge_a, tile_b, edge_b):
    return {
        "clue_type": "fit",
        "tile_a": tile_a,
        "edge_a": edge_a,
        "tile_b": tile_b,
        "edge_b": edge_b,
    }


def _photo(tile, row, col, up_edge):
    return {
        "clue_type": "photo",
        "tile": tile,
        "row": row,
        "col": col,
        "up_edge": up_edge,
    }


def _seg(tile, ep1=None, ep2=None):
    payload = {"tile": tile}
    if ep1 is not None:
        payload["endpoint1"] = ep1
    if ep2 is not None:
        payload["endpoint2"] = ep2
    return payload


def _cracks_map(client):
    body = client.get("/api/cracks").json()
    return {tuple(c["segment_ids"]): c for c in body["cracks"]}


# ---------------------------------------------------------------- 登记校验

def test_register_segment_validation(client):
    # 砖未登记
    r = client.post("/api/cracks/segments", json=_seg("A", {"edge": 1, "percent": 50}))
    assert r.status_code == 422

    client.post("/api/tiles", json={"tile_ids": ["A", "B"]})

    # 正常登记：单端点
    r = client.post("/api/cracks/segments", json=_seg("A", {"edge": 1, "percent": 50}))
    assert r.status_code == 201 and r.json()["status"] == "accepted"
    seg_a = r.json()["segment_id"]

    # 每块砖至多一段
    r = client.post("/api/cracks/segments", json=_seg("A", {"edge": 2, "percent": 30}))
    assert r.status_code == 409

    # 两端点落在同一边 -> 退回
    r = client.post(
        "/api/cracks/segments",
        json=_seg("B", {"edge": 1, "percent": 20}, {"edge": 1, "percent": 80}),
    )
    assert r.status_code == 422

    # 百分比必须 1..99
    for bad in (0, 100):
        r = client.post("/api/cracks/segments", json=_seg("B", {"edge": 1, "percent": bad}))
        assert r.status_code == 422
    # 边号必须 1..4
    r = client.post("/api/cracks/segments", json=_seg("B", {"edge": 5, "percent": 50}))
    assert r.status_code == 422

    # 无端点也允许（先占一段，端点后补由撤销重登实现）
    r = client.post("/api/cracks/segments", json=_seg("B"))
    assert r.status_code == 201
    assert seg_a >= 1


# ---------------------------------------------------------------- 无照片 -> 单段

def test_segments_without_photos_remain_standalone(client):
    client.post("/api/tiles", json={"tile_ids": ["A", "B"]})
    client.post("/api/clues/fit", json=_fit("A", 2, "B", 4))
    sa = client.post(
        "/api/cracks/segments", json=_seg("A", {"edge": 2, "percent": 40})
    ).json()["segment_id"]
    sb = client.post(
        "/api/cracks/segments", json=_seg("B", {"edge": 4, "percent": 60})
    ).json()["segment_id"]

    groups = _cracks_map(client)
    # 两块砖都没有直接照片：各自暂列单段，即使几何上本可对齐也不接通
    assert set(groups) == {(sa,), (sb,)}


# ---------------------------------------------------------------- 旋转跨缝接续

def test_aligned_segments_connect_across_seam(client):
    # A 右边贴 B 左边，同朝向
    client.post("/api/tiles", json={"tile_ids": ["A", "B"]})
    client.post("/api/clues/fit", json=_fit("A", 2, "B", 4))
    client.post("/api/clues/photo", json=_photo("A", 2, 3, 1))
    client.post("/api/clues/photo", json=_photo("B", 2, 4, 1))

    # A 右边自上而下 40% 对齐 B 左边自下而上 60%（顺时针百分比方向相反）
    sa = client.post(
        "/api/cracks/segments", json=_seg("A", {"edge": 2, "percent": 40})
    ).json()["segment_id"]
    sb = client.post(
        "/api/cracks/segments", json=_seg("B", {"edge": 4, "percent": 60})
    ).json()["segment_id"]

    groups = _cracks_map(client)
    assert tuple(sorted((sa, sb))) in groups
    crack = groups[tuple(sorted((sa, sb)))]
    assert crack["fully_repaired"] is False
    assert crack["segments"][0]["photo_located"] is True


def test_misaligned_segments_do_not_connect(client):
    client.post("/api/tiles", json={"tile_ids": ["A", "B"]})
    client.post("/api/clues/fit", json=_fit("A", 2, "B", 4))
    client.post("/api/clues/photo", json=_photo("A", 2, 3, 1))
    client.post("/api/clues/photo", json=_photo("B", 2, 4, 1))

    sa = client.post(
        "/api/cracks/segments", json=_seg("A", {"edge": 2, "percent": 40})
    ).json()["segment_id"]
    sb = client.post(
        "/api/cracks/segments", json=_seg("B", {"edge": 4, "percent": 40})  # 对不齐
    ).json()["segment_id"]

    groups = _cracks_map(client)
    assert set(groups) == {(sa,), (sb,)}


def test_rotated_tile_cross_seam_connection(client):
    # A 右边(2) 贴 B 上边(1)：推出 B 的 4 号边朝上（顺时针转 270°）
    client.post("/api/tiles", json={"tile_ids": ["A", "B"]})
    client.post("/api/clues/fit", json=_fit("A", 2, "B", 1))
    client.post("/api/clues/photo", json=_photo("A", 2, 3, 1))
    # B 的直接照片必须与试拼一致：格位 (2,4)，朝上的是 4 号边
    client.post("/api/clues/photo", json=_photo("B", 2, 4, 4))

    sa = client.post(
        "/api/cracks/segments", json=_seg("A", {"edge": 2, "percent": 40})
    ).json()["segment_id"]
    # 旋转后 B 的 1 号边朝左、指向 A；percent=60 与 A 的 40% 在墙缝同点
    sb = client.post(
        "/api/cracks/segments", json=_seg("B", {"edge": 1, "percent": 60})
    ).json()["segment_id"]

    groups = _cracks_map(client)
    assert tuple(sorted((sa, sb))) in groups


def test_only_direct_photo_tiles_connect_and_photo_add_merges(client):
    client.post("/api/tiles", json={"tile_ids": ["A", "B"]})
    client.post("/api/clues/fit", json=_fit("A", 2, "B", 4))
    client.post("/api/clues/photo", json=_photo("A", 2, 3, 1))  # 只给 A 直接照片

    sa = client.post(
        "/api/cracks/segments", json=_seg("A", {"edge": 2, "percent": 40})
    ).json()["segment_id"]
    sb = client.post(
        "/api/cracks/segments", json=_seg("B", {"edge": 4, "percent": 60})
    ).json()["segment_id"]

    # B 缺直接照片定位：暂列单段
    assert set(_cracks_map(client)) == {(sa,), (sb,)}

    # 补录 B 的照片 -> 两道单段合并成一道裂纹
    client.post("/api/clues/photo", json=_photo("B", 2, 4, 1))
    groups = _cracks_map(client)
    assert tuple(sorted((sa, sb))) in groups


# ---------------------------------------------------------------- 报完工

def _setup_two_segment_crack(client):
    client.post("/api/tiles", json={"tile_ids": ["A", "B"]})
    client.post("/api/clues/fit", json=_fit("A", 2, "B", 4))
    client.post("/api/clues/photo", json=_photo("A", 2, 3, 1))
    client.post("/api/clues/photo", json=_photo("B", 2, 4, 1))
    sa = client.post(
        "/api/cracks/segments", json=_seg("A", {"edge": 2, "percent": 40})
    ).json()["segment_id"]
    sb = client.post(
        "/api/cracks/segments", json=_seg("B", {"edge": 4, "percent": 60})
    ).json()["segment_id"]
    return sa, sb


def test_complete_exact_crack_and_query_repaired(client):
    sa, sb = _setup_two_segment_crack(client)

    # 只报其中一段 -> 整笔退回，原进度不变
    r = client.post("/api/cracks/complete", json={"segment_ids": [sa]})
    assert r.status_code == 200 and r.json()["status"] == "rejected"
    body = client.get("/api/cracks").json()
    assert body["total_repaired_segments"] == 0

    # 整组报完工 -> 生效
    r = client.post("/api/cracks/complete", json={"segment_ids": [sb, sa]})  # 乱序也行
    out = r.json()
    assert out["status"] == "completed"
    assert out["newly_repaired"] == sorted([sa, sb])

    crack = _cracks_map(client)[tuple(sorted((sa, sb)))]
    assert crack["fully_repaired"] is True
    assert crack["repaired_segment_ids"] == sorted([sa, sb])

    # 幂等重复报：无新补段
    r = client.post("/api/cracks/complete", json={"segment_ids": [sa, sb]})
    out = r.json()
    assert out["status"] == "completed"
    assert out["newly_repaired"] == []
    assert out["already_repaired"] == sorted([sa, sb])


def test_complete_rejects_mixed_groups_and_unknown(client):
    sa, sb = _setup_two_segment_crack(client)
    # 第三块独立砖、独立裂纹
    client.post("/api/tiles", json={"tile_ids": ["C"]})
    sc = client.post(
        "/api/cracks/segments", json=_seg("C", {"edge": 1, "percent": 50})
    ).json()["segment_id"]

    # 混报两道裂纹 -> 退回
    r = client.post("/api/cracks/complete", json={"segment_ids": [sa, sb, sc]})
    assert r.json()["status"] == "rejected"

    # 不存在的段号 -> 422
    r = client.post("/api/cracks/complete", json={"segment_ids": [999]})
    assert r.status_code == 422

    # 空报 -> 422
    r = client.post("/api/cracks/complete", json={"segment_ids": []})
    assert r.status_code == 422


def test_repair_marks_survive_split_and_merge(client):
    sa, sb = _setup_two_segment_crack(client)
    client.post("/api/cracks/complete", json={"segment_ids": [sa, sb]})

    # 撤销 B 的照片 -> 裂纹拆成两道单段，已补标记仍保留
    photo_b = [
        c for c in client.get("/api/clues").json()["photo_clues"] if c["tile"] == "B"
    ][0]
    client.post(
        "/api/clues/revoke",
        json={"clue_type": "photo", "clue_id": photo_b["id"]},
    )
    groups = _cracks_map(client)
    assert set(groups) == {(sa,), (sb,)}
    assert groups[(sa,)]["repaired_segment_ids"] == [sa]
    assert groups[(sb,)]["repaired_segment_ids"] == [sb]

    # 分组变动后按新的单段裂纹报工：段已补，幂等成功、进度未丢
    r = client.post("/api/cracks/complete", json={"segment_ids": [sa]})
    assert r.json()["status"] == "completed"
    assert r.json()["already_repaired"] == [sa]

    # 重新补录照片 -> 重新合并，已补段仍记为已补
    client.post("/api/clues/photo", json=_photo("B", 2, 4, 1))
    crack = _cracks_map(client)[tuple(sorted((sa, sb)))]
    assert crack["repaired_segment_ids"] == sorted([sa, sb])
    assert crack["fully_repaired"] is True


def test_revoke_crack_segment(client):
    client.post("/api/tiles", json={"tile_ids": ["A"]})
    sa = client.post(
        "/api/cracks/segments", json=_seg("A", {"edge": 1, "percent": 50})
    ).json()["segment_id"]

    r = client.post("/api/cracks/revoke", json={"clue_type": "crack", "clue_id": sa})
    assert r.json()["status"] == "revoked"
    assert client.get("/api/cracks").json()["total_segments"] == 0

    # 撤销不存在的段 -> 404
    r = client.post("/api/cracks/revoke", json={"clue_type": "crack", "clue_id": sa})
    assert r.status_code == 404

    # 统一撤销入口也支持 crack
    sa2 = client.post(
        "/api/cracks/segments", json=_seg("A", {"edge": 1, "percent": 50})
    ).json()["segment_id"]
    r = client.post(
        "/api/clues/revoke", json={"clue_type": "crack", "clue_id": sa2}
    )
    assert r.json()["status"] == "revoked"


# ---------------------------------------------------------------- 纯几何单测

def test_wall_point_rotation_mapping():
    from app.cracks import CrackEndpoint, wall_point

    # A(2,3) 朝向 1：右边 40% -> 墙缝点 (400, 240)
    assert wall_point(2, 3, 1, CrackEndpoint(2, 40)) == (400, 240)
    # B(2,4) 朝向 4（转 270°）：1 号边 60% 旋转后落在同一墙缝点
    assert wall_point(2, 4, 4, CrackEndpoint(1, 60)) == (400, 240)
    # 同朝向左右邻砖：右边 p 与左边 (100-p) 对齐
    assert wall_point(2, 3, 1, CrackEndpoint(2, 40)) == wall_point(
        2, 4, 1, CrackEndpoint(4, 60)
    )
