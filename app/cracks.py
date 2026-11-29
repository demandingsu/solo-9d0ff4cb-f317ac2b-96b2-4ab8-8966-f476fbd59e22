"""裂纹接续纯函数模块（不碰数据库）。

几何约定
--------
* 砖四边按砖自身正面坐标系顺时针编号：1=上，2=右，3=下，4=左。
* 端点百分比 p（1..99）= 沿该边顺时针方向、从该边起点量出的百分比。
  顺时针沿砖周界走一圈经过 1→2→3→4，故各边起点为：
  1 上边：左上角，向右量；2 右边：右上角，向下量；
  3 下边：右下角，向左量；4 左边：左下角，向上量。
* 砖在墙格 (row, col) 内占 [col, col+1] × [row, row+1]（y 向下）。
* 朝向 up_edge=u 表示砖自身 u 号边朝上，即局部坐标顺时针旋转 k=u-1 个 90°。

所有坐标放大 100 倍用整数表示，杜绝浮点误差：
两块砖的端点墙坐标 (WX, WY) 完全相等，即“同一条缝两侧的点对齐”，裂纹接通。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

# 局部端点坐标（×100）：边号 -> (局部X, 局部Y)，坐标原点为砖左上角
_LOCAL_POINT = {
    1: lambda p: (p, 0),        # 上边：左上 -> 右上
    2: lambda p: (100, p),      # 右边：右上 -> 右下
    3: lambda p: (100 - p, 100),  # 下边：右下 -> 左下
    4: lambda p: (0, 100 - p),  # 左边：左下 -> 左上
}


@dataclass(frozen=True)
class CrackEndpoint:
    edge: int
    percent: int


@dataclass(frozen=True)
class CrackSegmentRecord:
    """一段裂纹登记：段号 id、所属砖 tile、至多两个端点。"""

    id: int
    tile: str
    endpoint1: Optional[CrackEndpoint]
    endpoint2: Optional[CrackEndpoint]

    def endpoints(self) -> list[CrackEndpoint]:
        return [ep for ep in (self.endpoint1, self.endpoint2) if ep is not None]


def local_point(endpoint: CrackEndpoint) -> tuple[int, int]:
    """端点在砖自身坐标系内的局部坐标（×100）。"""
    return _LOCAL_POINT[endpoint.edge](endpoint.percent)


def rotate_cw(x: int, y: int, times: int) -> tuple[int, int]:
    """局部点 (x,y) 绕砖中心顺时针旋转 times 个 90°（坐标均已 ×100）。"""
    times %= 4
    if times == 0:
        return x, y
    if times == 1:
        return 100 - y, x
    if times == 2:
        return 100 - x, 100 - y
    return y, 100 - x


def wall_point(
    row: int, col: int, up_edge: int, endpoint: CrackEndpoint
) -> tuple[int, int]:
    """把砖边端点按照片格位 (row,col) 与朝向 up_edge 换算成墙坐标（×100）。"""
    lx, ly = local_point(endpoint)
    rx, ry = rotate_cw(lx, ly, up_edge - 1)
    return 100 * col + rx, 100 * row + ry


def build_crack_groups(
    segments: list[CrackSegmentRecord],
    direct_photos: dict[str, tuple[int, int, int]],
) -> dict[int, list[int]]:
    """按接续关系把裂纹段分组。

    ``direct_photos`` 为“直接登记了照片”的砖 -> (row, col, up_edge)。
    缺少直接照片定位的砖，其裂纹暂列单段（不参与任何接续）。

    返回：组内最小段号 -> 该组全部段号（升序）。
    """
    # 并查集
    parent: dict[int, int] = {seg.id: seg.id for seg in segments}

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            # 恒以较小段号为根，组 id 稳定可读
            if ra < rb:
                parent[rb] = ra
            else:
                parent[ra] = rb

    # 墙坐标点 -> 落在该点的 (段号) 列表；同一墙点对齐即接通
    point_owners: dict[tuple[int, int], list[int]] = {}
    for seg in segments:
        photo = direct_photos.get(seg.tile)
        if photo is None:
            continue  # 缺少直接照片定位：暂列单段
        row, col, up_edge = photo
        for ep in seg.endpoints():
            wp = wall_point(row, col, up_edge, ep)
            owners = point_owners.setdefault(wp, [])
            for other_id in owners:
                if other_id != seg.id:
                    union(seg.id, other_id)
            owners.append(seg.id)

    groups: dict[int, list[int]] = {}
    for seg in segments:
        root = find(seg.id)
        groups.setdefault(root, []).append(seg.id)
    return {root: sorted(ids) for root, ids in sorted(groups.items())}
