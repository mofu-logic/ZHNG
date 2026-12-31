"""行シリアライザ（共有モジュール）。

/api/v1 の各ハンドラと画面系ルートが共通で使う行シリアライザを
ここに集約する（#78 単位2b-1、PR #183 レビュー推奨 P-1）。
もとは _date_out / _benefit_memo_out / _candidate_out が
routes/pages.py に、他が main.py にあった。定義はこの1か所だけにし、
利用側はここから import する（このモジュールから main.py を
import する方向は作らない）。
"""
from app.core.yield_change import benefit_yield, price_change
from app.formatting import fnum
from app.services import derive_trade_status


def _date_out(v):
    return v.isoformat() if v is not None else None

def _dates_out(v):
    # 届いた日の配列を時系列（昇順）の ISO 文字列で出す。
    # benefits 行が無い銘柄（LEFT JOIN の null）は空配列。
    return sorted(d.isoformat() for d in (v or []))

def _buy_out(r):
    return dict(
        id=r["id"], code=r["code"], name=r["name"],
        avg_price=fnum(r["avg_price"]), shares=r["shares"],
        policy=r.get("policy"),
        trigger_note=r["trigger_note"], note=r["note"],
        status=derive_trade_status(
            r["shares"], r["executed_shares"], r["status"]),
        account_type=r["account_type"], cancelled_at=r["cancelled_at"],
        order_start_date=_date_out(r["order_start_date"]),
        executed_date=_date_out(r["executed_date"]),
        executed_shares=r["executed_shares"],
        broker=r.get("broker"),
    )

def _sale_out(r):
    return dict(
        id=r["id"], code=r["code"], name=r["name"],
        buy_price=fnum(r["buy_price"]),
        sell_price=fnum(r["sell_price"]), sell_shares=r["sell_shares"],
        executed_shares=r["executed_shares"],
        order_start_date=_date_out(r["order_start_date"]),
        executed_date=_date_out(r["executed_date"]),
        profit=fnum(r["profit"]),
        status=derive_trade_status(
            r["sell_shares"], r["executed_shares"], r["status"]),
        memo=r["memo"],
        account_type=r["account_type"], cancelled_at=r["cancelled_at"],
        broker=r.get("broker"),
    )

def _benefit_out(r):
    return dict(
        code=r["code"], name=r.get("name"),
        dividend_forecast=fnum(r["dividend_forecast"]),
        dividend_disc_date=_date_out(r.get("dividend_disc_date")),
        benefit_value=fnum(r["benefit_value"]),
        benefit_desc=r["benefit_desc"],
        benefit_status=r.get("benefit_status") or "未設定",
        benefit_record_months=list(r.get("benefit_record_months") or []),
        benefit_official_url=r.get("benefit_official_url"),
        benefit_updated_on=_date_out(r.get("benefit_updated_on")),
    )

def _stock_judgment_out(r):
    if r is None:
        return None
    return dict(
        code=r["code"],
        judgment_on=_date_out(r["judgment_on"]),
        judgment_note=r["judgment_note"],
        policy=r["policy"],
        funding_target=r["funding_target"],
    )

def _holding_out(r):
    return dict(
        id=r["id"], code=r["code"], name=r.get("name"),
        account_type=r["account_type"],
        avg_price=fnum(r["avg_price"]), shares=r["shares"],
        broker=r.get("broker"),
    )

def _holding_event_out(r):
    return dict(
        id=r["id"], code=r["code"], account_type=r["account_type"],
        kind=r["kind"], source_type=r["source_type"],
        source_id=r["source_id"], delta_shares=r["delta_shares"],
        shares_before=r["shares_before"], shares_after=r["shares_after"],
        avg_price_before=fnum(r["avg_price_before"]),
        avg_price_after=fnum(r["avg_price_after"]),
        reverses_event_id=r["reverses_event_id"],
        created_at=r["created_at"],
        broker=r.get("broker"),
        event_date=_date_out(r.get("event_date")),
        abs_shares=r.get("abs_shares"),
        abs_avg_price=fnum(r.get("abs_avg_price")),
        price=fnum(r.get("price")),
        corrects_event_id=r.get("corrects_event_id"),
        voided_at=r.get("voided_at"),
        not_in_baseline=bool(r.get("not_in_baseline")),
        ratio=fnum(r.get("ratio")),
        event_group_id=r.get("event_group_id"),
    )

def _benefit_memo_out(r):
    return dict(
        code=r["code"], name=r.get("name"),
        benefit_status=r.get("benefit_status"),
        shareholder_no=r["shareholder_no"],
        benefit_type=r["benefit_type"],
        form_arrival_dates=_dates_out(r.get("form_arrival_dates")),
        application_deadline=_date_out(r["application_deadline"]),
        item_arrival_dates=_dates_out(r.get("item_arrival_dates")),
        application_status=r["application_status"],
        memo=r["memo"],
    )

def _candidate_out(r):
    close = fnum(r["close_price"])
    prev = fnum(r["prev_close"])
    change, change_pct = price_change(close, prev)
    target = fnum(r["target_price"])
    # 優待込み利回りは配当利回りと同じ % 単位で出す（画面表示用）。
    yb = benefit_yield(
        fnum(r["dividend_forecast"]), fnum(r.get("benefit_value")),
        close, r.get("total_shares"))
    return dict(
        code=r["code"], name=r["name"],
        benefit_status=r.get("benefit_status") or "未設定",
        benefit_value=fnum(r.get("benefit_value")),
        benefit_desc=r.get("benefit_desc"),
        benefit_record_months=list(r.get("benefit_record_months") or []),
        benefit_official_url=r.get("benefit_official_url"),
        benefit_updated_on=_date_out(r.get("benefit_updated_on")),
        benefit_yield=None if yb is None else yb * 100,
        added_at=r["added_at"].isoformat() if r["added_at"] else None,
        snap_date=_date_out(r["snap_date"]),
        close_price=close, prev_close=prev,
        change=change, change_pct=change_pct,
        dividend_forecast=fnum(r["dividend_forecast"]),
        dividend_disc_date=_date_out(r.get("dividend_disc_date")),
        dividend_yield=fnum(r["dividend_yield"]),
        per=fnum(r["per"]), pbr=fnum(r["pbr"]),
        pbr_disc_date=_date_out(r.get("pbr_disc_date")),
        equity_ratio=fnum(r["equity_ratio"]),
        equity_ratio_disc_date=_date_out(
            r.get("equity_ratio_disc_date")),
        roe=fnum(r.get("roe")),
        roe_disc_date=_date_out(r.get("roe_disc_date")),
        policy=r["policy"], memo=r["memo"], target_price=target,
        priority=r.get("priority"),
        judgment_updated_on=_date_out(r["judgment_updated_on"]),
        reached=(target is not None and close is not None
                 and close <= target),
    )
