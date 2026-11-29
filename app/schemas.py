"""请求/响应 Pydantic 模型。"""

from __future__ import annotations

from typing import List, Literal, Optional, Union

from pydantic import BaseModel, Field, field_validator

Edge = Field(ge=1, le=4, description="砖边编号 1=上 2=右 3=下 4=左（顺时针）")


class FitClueIn(BaseModel):
    clue_type: Literal["fit"] = "fit"
    tile_a: str = Field(description="第一块砖编号")
    edge_a: int = Edge
    tile_b: str = Field(description="第二块砖编号")
    edge_b: int = Edge

    @field_validator("tile_a", "tile_b")
    @classmethod
    def _non_empty(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("砖号不能为空")
        return v


class PhotoClueIn(BaseModel):
    clue_type: Literal["photo"] = "photo"
    tile: str = Field(description="砖编号")
    row: int = Field(description="原墙行号（向下递增）")
    col: int = Field(description="原墙列号（向右递增）")
    up_edge: int = Edge

    @field_validator("tile")
    @classmethod
    def _non_empty(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("砖号不能为空")
        return v


class ClueBatchIn(BaseModel):
    clues: List[Union[FitClueIn, PhotoClueIn]] = Field(
        description="fit / photo 线索混合列表，逐条试拼，冲突的退回"
    )


class TileRegisterIn(BaseModel):
    tile_ids: List[str]
    note: Optional[str] = None


class RevokeIn(BaseModel):
    clue_type: Literal["fit", "photo", "crack"]
    clue_id: int


# ---------------------------------------------------------------- 裂纹

class CrackEndpointIn(BaseModel):
    edge: int = Edge
    percent: int = Field(
        ge=1, le=99, description="沿该边顺时针从起点量出的百分比，取 1..99 的整数"
    )


class CrackSegmentIn(BaseModel):
    tile: str = Field(description="裂纹段所在砖编号（每块砖至多一段）")
    endpoint1: Optional[CrackEndpointIn] = Field(default=None, description="第一个落在砖边的端点")
    endpoint2: Optional[CrackEndpointIn] = Field(default=None, description="第二个落在砖边的端点（至多两个）")

    @field_validator("tile")
    @classmethod
    def _non_empty(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("砖号不能为空")
        return v


class RepairCompleteIn(BaseModel):
    segment_ids: List[int] = Field(
        description="报完工的整组段号；生效时这些段必须恰好组成一道裂纹"
    )


class ClueResultOut(BaseModel):
    status: str
    clue_type: str
    clue_id: Optional[int] = None
    conflict_tiles: Optional[List[str]] = None
    reason: Optional[str] = None


class TilePlacementOut(BaseModel):
    tile_id: str
    piece_id: str
    kind: Literal["absolute", "relative"]
    row: int
    col: int
    up_edge: int = Field(description="当前朝上的砖边编号 1..4")


class SolutionOut(BaseModel):
    tiles: List[TilePlacementOut]
    pieces: List[dict]
