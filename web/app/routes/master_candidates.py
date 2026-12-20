"""購入候補と銘柄コード解決のルート
（/api/v1/candidates、/api/v1/stocks/resolve）。

routes/master.py から切り出した（Issue #441）。候補の株価取得に使う
fetch_one_quote の実体は入口（routes/master.py）が所有し、テストが
app.routes.master.fetch_one_quote を差し替える接点を従来どおり効かせる
ため、呼び出し時点で現在の実体を引く getter を注入して router を
組み立てる（master_benefits と同じ型）。
"""
import asyncio
import re

from fastapi import APIRouter, HTTPException

from app import fetch_service
from app.db import db
from app.observability import emit_event
from app.routes.serializers import _candidate_out
from app.schemas import (
    CandidateIn,
    CandidateOut,
    CandidatePreviewOut,
    CandidateUpdateIn,
    StockResolveOut,
)
from app.services import (
    candidate_exists,
    delete_candidate,
    list_candidate_rows,
    register_candidate,
    update_candidate,
)


def _fetched_price_or_prev_close(price, fields):
    """取得した価格（無ければ前日終値代替、どちらも無ければ None）。

    A live price wins as-is. When there is no current price,
    the previous close stands in for it and the caller flags the
    substitution so the UI can say so. With neither, the price is
    simply absent (None, not a substitute): having no price is not
    a reason to block preview or registration (2026-12-20
    decision; a newly listed stock may not be in the quotation
    table yet, or may have no trades). The list shows "―" then.
    Shared by preview and create so the two cannot drift."""
    if price is not None:
        return price, False
    prev_close = fields.get("前日終値")
    if prev_close is None or prev_close <= 0:
        return None, False
    return prev_close, True


def _guard_candidate_price(price, fields):
    """候補経路の保存前ガード（#79）：解決後の実効価格（前日終値
    代替を含む）に対して価格妥当性の条件だけを適用する。始値・
    高値・安値・出来高は候補経路では保存・使用しないため、その
    全欠落の条件は適用しない（J1）。ガードは候補経路側に置き、
    fetch_one_quote には入れない（J2）。"""
    rejection = fetch_service._price_plausibility_rejection(price, fields)
    if rejection is not None:
        raise RuntimeError(f"implausible quote rejected: {rejection}")


def make_router(*, get_fetch_one_quote):
    """fetch_one_quote の getter を注入して router を作る。"""
    router = APIRouter()

    @router.put("/api/v1/candidates/{code}", response_model=CandidateOut, tags=["candidates"])
    def api_candidates_update(code: str, payload: CandidateUpdateIn):
        code = code.strip().upper()
        with db() as conn:
            updated = update_candidate(
                conn, code, **payload.model_dump(exclude_unset=True)
            )
            conn.commit()
            if not updated:
                raise HTTPException(
                    status_code=404, detail="購入候補に登録されていません"
                )
            row = [r for r in list_candidate_rows(conn) if r["code"] == code][0]
        emit_event("candidate.updated", code=code)
        return _candidate_out(row)


    @router.get("/api/v1/candidates", response_model=list[CandidateOut], tags=["candidates"])
    def api_candidates_list():
        with db() as conn:
            rows = list_candidate_rows(conn)
        return [_candidate_out(r) for r in rows]

    @router.get("/api/v1/stocks/resolve/{code}", response_model=StockResolveOut, tags=["stocks"])
    def api_stocks_resolve(code: str):
        """名前解決専用の軽い解決（追加フォーム用）。

        マスタ（stocks）にあればそれを返し、無ければ取得して名前だけを
        返す。候補プレビューのような価格の要求はしない。解決だけでは
        マスタへ登録しない（登録は POST /api/v1/holdings の仕事）。
        """
        code = code.strip().upper()
        if not re.fullmatch(r"[0-9A-Za-z]{4,5}", code):
            raise HTTPException(
                status_code=422, detail="銘柄コードの形式が正しくありません"
            )
        with db() as conn:
            row = conn.execute(
                "SELECT name FROM stocks WHERE code = %s", (code,)
            ).fetchone()
        if row is not None and row["name"]:
            return dict(code=code, name=row["name"])
        try:
            _market, name, _price, _fields = asyncio.run(
                get_fetch_one_quote()(code, allow_no_price=True))
        except RuntimeError as e:
            # 解決失敗の理由（相場表の最新取り込み日と対処）を出す
            raise HTTPException(status_code=404, detail=str(e))
        if not name:
            raise HTTPException(
                status_code=404, detail="銘柄が見つかりませんでした")
        return dict(code=code, name=name)


    @router.get("/api/v1/candidates/preview/{code}", response_model=CandidatePreviewOut, tags=["candidates"])
    def api_candidates_preview(code: str):
        """Fetch a quote without registering it (the UI shows the stock
        name next to the register button so a mistyped code is caught
        before registration)."""
        code = code.strip().upper()
        if not re.fullmatch(r"[0-9A-Za-z]{4,5}", code):
            raise HTTPException(
                status_code=422, detail="銘柄コードの形式が正しくありません"
            )
        try:
            market, name, price, fields = asyncio.run(get_fetch_one_quote()(code, allow_no_price=True))
        except RuntimeError as e:
            # 解決失敗の理由（相場表の最新取り込み日と対処）を出す
            raise HTTPException(status_code=404, detail=str(e))
        try:
            price, price_is_prev_close = _fetched_price_or_prev_close(
                price, fields
            )
            if price is not None:
                _guard_candidate_price(price, fields)
        except RuntimeError:
            # 候補価格ガードによる拒否は従来文言のまま（#79）
            raise HTTPException(status_code=404, detail="銘柄が見つかりませんでした")
        return dict(code=code, name=name, close_price=price,
                    price_is_prev_close=price_is_prev_close)


    @router.post("/api/v1/candidates", status_code=201, response_model=CandidateOut, tags=["candidates"])
    def api_candidates_create(payload: CandidateIn):
        code = payload.code.strip().upper()
        with db() as conn:
            if candidate_exists(conn, code):
                raise HTTPException(
                    status_code=409,
                    detail="この銘柄はすでに購入候補に登録されています",
                )
        # Registration fetches the quote right away; a code that cannot be
        # fetched at all is not registered. A fetched price is not
        # stored, so the response price comes from the same source as
        # the list (current_prices, or the latest snapshot's previous
        # close). Having no price at all (neither fetched nor listed)
        # does not block registration (2026-12-20 decision); the
        # plausibility guard still rejects an implausible fetched
        # price (or previous-close substitute) when one is present.
        try:
            market, name, price, fields = asyncio.run(get_fetch_one_quote()(code, allow_no_price=True))
            effective_price, _ = _fetched_price_or_prev_close(
                price, fields
            )
            if effective_price is not None:
                _guard_candidate_price(effective_price, fields)
        except RuntimeError as e:
            raise HTTPException(
                status_code=502, detail=f"銘柄情報を取得できませんでした: {e}"
            )
        if not name:
            name = code  # title parse missed; stocks.name is NOT NULL
        with db() as conn:
            register_candidate(conn, code, market, name,
                               fields.get("業種"))
            # Candidate registration writes no price store: no daily
            # snapshot is written for a research stock (Issue #137),
            # and the current price is read from the imported
            # snapshots (current_prices). Indicators resolved from
            # J-Quants are saved onto the latest quotation-imported
            # snapshot row when one exists (Issue #502).
            fetch_service._update_latest_snapshot_indicators(
                conn, code, fields)
            conn.commit()
            row = [r for r in list_candidate_rows(conn) if r["code"] == code][0]
        emit_event("candidate.added", code=code, name=name)
        out = _candidate_out(row)
        # The response price is the listed price (same row the list
        # shows); the flag only says that price is the previous-close
        # substitute, i.e. no current_prices close exists yet.
        out["price_is_prev_close"] = (
            row["current_price"] is None
            and row["close_price"] is not None
        )
        return out


    @router.delete("/api/v1/candidates/{code}", status_code=204, tags=["candidates"])
    def api_candidates_delete(code: str):
        code = code.strip().upper()
        with db() as conn:
            deleted = delete_candidate(conn, code)
            conn.commit()
        if not deleted:
            raise HTTPException(
                status_code=404, detail="購入候補に登録されていません"
            )
        emit_event("candidate.deleted", code=code)
        return None

    return router
