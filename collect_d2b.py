"""국방전자조달 시설공사 개찰결과 수집 → 나라장터와 같은 형식으로 data/YYYY-MM/{bids,bidders,prices,notices}.csv
대상: 전기공사업 면허 + 지역제한 강원 또는 제한없음 (강원 업체가 참가 가능한 공고) — 경쟁입찰 + 공개수의(소액 수의)
매 실행: 최근 3일 + 과거를 1주씩 거꾸로 (data/d2b_cursor.txt, 하한 BACKFILL_UNTIL). 하루 LIMIT 회.
이미 확인한 공고(대상 아님 포함)는 data/d2b_seen.txt에 기록해 재조회하지 않음.
"""
import os, re, sys, time
from datetime import datetime, timedelta, timezone
from pathlib import Path
import d2b
from collect import save

DATA = Path(__file__).parent / "data"
CURSOR = DATA / "d2b_cursor.txt"
SEEN = DATA / "d2b_seen.txt"
NEGO_CURSOR = DATA / "d2b_nego_cursor.txt"
BACKFILL_UNTIL = datetime(2025, 7, 1)
NEGO_UNTIL = datetime(2026, 10, 22)   # 공개수의 과거 채우기 하한 (공고당 1,000~3,000곳 참가라 저장소가 커지지 않게 추천 시작 뒤만)
LIMIT = int(os.environ.get("CALL_LIMIT") or 1500)   # 운영계정(2026-10-21). 실행 시간 기준

STOP_AT = float(os.environ.get("STOP_AT") or "inf")   # 이 시각(epoch)이 지나면 중단 (추가 수집용)
KST = timezone(timedelta(hours=9))
RECHECK_DAYS = 3   # 개찰 후 결과가 아직 없으면 이 기간 동안은 다음 실행에서 다시 확인


class Budget(Exception):
    pass


def store(no, od, name, openg, ornt, B, d, bs, bidders):
    """공고 1건을 나라장터와 같은 형식으로 저장 (경쟁입찰·공개수의 공통). 새 투찰 행 수"""
    Y = [float(b["planPrce"]) for b in bs if b.get("choiYsno") == "Y"]
    E = round(sum(Y) / len(Y)) if Y else ""
    m = d2b.dt(openg)[:7]
    k = dict(bidNtceNo=no, bidNtceOrd=od)
    prices = [{**k, "bidNtceNm": name, "plnprc": E, "bssamt": B, "totRsrvtnPrceNum": len(bs),
               "compnoRsrvtnPrceSno": b["epprRank"], "bsisPlnprc": b["planPrce"], "drwtYn": b.get("choiYsno", "")} for b in bs]
    notice = {**k, "bssamt": B, "rsrvtnPrceRngBgnRate": d.get("asessRtLwlt", ""), "rsrvtnPrceRngEndRate": d.get("asessRtUplmt", ""),
              "bidPrceCalclAYn": "Y", "A": d2b.a_value(d), "sucsfbidLwltRate": d.get("scsbidLwltRt") or "-",
              **{f: d.get(f, "") for f in d2b.A_FIELDS}}
    bid = {**k, "bidNtceNm": name, "opengDt": d2b.dt(openg), "prtcptCnum": len(bidders),
           "ntceInsttNm": ornt, "dminsttNm": d.get("lc", ""), "src": "D2B", "areaLmtt": d.get("areaLmttList") or "제한없음"}
    new = save(m, "bidders", [{**k, **b} for b in bidders], ["bidNtceNo", "bidNtceOrd", "prcbdrBizno"])
    save(m, "prices", prices, ["bidNtceNo", "bidNtceOrd", "compnoRsrvtnPrceSno"])
    save(m, "notices", [notice], ["bidNtceNo", "bidNtceOrd"])
    save(m, "bids", [bid], ["bidNtceNo", "bidNtceOrd"])   # bids를 마지막에 저장
    return new


def collect_nego(start, end, label, seen):
    """시설 공개수의(소액 수의) 전기공사 결과 — 순위는 참가업체 비고의 'N순위', 미달은 '낙찰하한가미만' (2027-01-01 추가, 전에는 수집 안 함)"""
    n = [0, 0]
    if time.time() >= STOP_AT: raise Budget()
    for x in d2b.nego_results(start.strftime("%Y%m%d"), end.strftime("%Y%m%d")):
        no, od = d2b.ntce_no(x)
        if f"{no}|{od}|수의" in seen: continue
        if d2b.calls > LIMIT - 8 or time.time() >= STOP_AT: raise Budget()
        d = d2b.nego_detail(x)
        if not d or not d2b.eligible(d):
            seen.add(f"{no}|{od}|수의"); continue
        key = dict(cntrwkNo=x["cntrwkNo"], orntCode=x["orntCode"], ntatPlanDate=x["ntatPlanDate"])
        bs = d2b.get(d2b.RS, "getFcltyOthbcVltrnNtatResultBsicList", **key)
        mn = d2b.get(d2b.RS, "getFcltyOthbcVltrnNtatResultMnufList", **key, pblancOdr=x["pblancOdr"]) if bs else []   # 차수를 안 주면 0건
        if not bs or not mn: continue   # 결과 미등록 → 다음 실행에서 다시 확인 (기간이 지나면 끝)
        seen.add(f"{no}|{od}|수의")
        num = lambda s: (re.match(r"(\d+)순위", s or "") or [None, ""])[1]
        first = any(num(b.get("negnNote")) == "1" for b in mn)
        rank = lambda s: num(s) or ("1" if s == "낙찰" and not first else "")   # 1순위 업체는 비고가 '낙찰'로만 옴
        bidders = [{"opengRank": rank(b.get("negnNote")), "prcbdrBizno": b.get("bznsRgnb", ""), "prcbdrNm": b.get("mfkrName", ""), "prcbdrCeoNm": b.get("rptrKore", ""),
                    "bidprcAmt": b.get("tnegnAmnt", ""), "bidprcrt": b.get("negnRate", ""),
                    "rmrk": "낙찰하한선 미달" if "미만" in b.get("negnNote", "") else "정상" if rank(b.get("negnNote")) else b.get("negnNote", ""),
                    "bidprcDt": d2b.dt(b.get("gpsTime", ""))} for b in mn]
        n[1] += store(no, od, x["othbcNtatNm"], d.get("opengDt") or x["othbcNtatDt"], x.get("ornt", ""), int(float(d.get("bsisPreparPc") or 0)), d, bs, bidders); n[0] += 1
    print(f"[{label}] {start:%Y-%m-%d}~{end:%Y-%m-%d}: 공고 {n[0]} / 투찰 {n[1]} (누적 호출 {d2b.calls})")


def collect(start, end, label, seen):
    n = [0, 0]
    if time.time() >= STOP_AT: raise Budget()   # 목록 조회 전에도 확인 (확인 완료 공고만 있는 주는 루프 안 확인에 안 걸림)
    today = datetime.now(KST).strftime("%Y%m%d")
    for x in d2b.notices(start.strftime("%Y%m%d"), end.strftime("%Y%m%d")):
        no, od = d2b.ntce_no(x)
        if f"{no}|{od}" in seen or x["opengDt"][:8] > today: continue
        if d2b.calls > LIMIT - 8 or time.time() >= STOP_AT: raise Budget()
        d = d2b.detail(x)
        if not d or not d2b.eligible(d):
            seen.add(f"{no}|{od}"); continue
        key = dict(cntrwkNo=x["cntrwkNo"], orntCode=x["orntCode"], ntatPlanDate=x["opengDt"][:8])
        bs = d2b.get(d2b.RS, "getFcltyCmpetBidResultBsicList", **key)
        mn = d2b.get(d2b.RS, "getFcltyCmpetBidResultMnufList", **key) if bs else []
        if not bs or not mn:   # 유찰이거나 결과 미등록 → 개찰 후 RECHECK_DAYS일 지나야 확인 완료로 기록
            if x["opengDt"][:8] <= (datetime.now(KST) - timedelta(days=RECHECK_DAYS)).strftime("%Y%m%d"): seen.add(f"{no}|{od}")
            continue
        seen.add(f"{no}|{od}")
        bidders = [{"opengRank": int(b["bidnRank"]) if (b.get("bidnRank") or "0").isdigit() and int(b["bidnRank"]) else "",
                    "prcbdrBizno": b.get("bznsRgnb", ""), "prcbdrNm": b.get("mfkrName", ""), "prcbdrCeoNm": b.get("rptrKore", ""),
                    "bidprcAmt": b.get("tbidAmnt", ""), "bidprcrt": b.get("bidnRate", ""),
                    "rmrk": "낙찰하한선 미달" if "미만" in b.get("bidxNote", "") else (b.get("bidxNote") if "취소" in b.get("bidxNote", "") else "정상"),
                    "bidprcDt": d2b.dt(b.get("gpsTime", ""))} for b in mn]
        n[1] += store(no, od, x["cntrwkNm"], x["opengDt"], x.get("ornt", ""), int(float(x.get("baseAmnt") or 0)), d, bs, bidders); n[0] += 1
    print(f"[{label}] {start:%Y-%m-%d}~{end:%Y-%m-%d}: 공고 {n[0]} / 투찰 {n[1]} (누적 호출 {d2b.calls})")


def main():
    if not d2b.KEY: sys.exit("DATA_GO_KR_KEY 미설정")
    seen = set(SEEN.read_text().split()) if SEEN.exists() else set()
    today = datetime.now()
    try:
        collect(today - timedelta(days=3), today, "일일", seen)
        collect_nego(today - timedelta(days=3), today, "공개수의", seen)
        for path, until, fn, label in ((CURSOR, BACKFILL_UNTIL, collect, "과거"), (NEGO_CURSOR, NEGO_UNTIL, collect_nego, "과거 공개수의")):
            cur = datetime.strptime(path.read_text().strip(), "%Y-%m-%d") if path.exists() else today - timedelta(days=3)
            while cur > until:
                s = max(cur - timedelta(days=7), until)
                fn(s, cur - timedelta(days=1), label, seen)
                cur = s
                path.write_text(cur.strftime("%Y-%m-%d"))
    except Budget:
        print(f"마감 시각 도달 ({d2b.calls}회). 다음 실행에서 이어서." if time.time() >= STOP_AT else f"호출 한도 도달 ({d2b.calls}회). 다음 실행에서 이어서.")
    except RuntimeError as e:
        print("오류:", e)
    SEEN.write_text("\n".join(sorted(seen)) + "\n")
    print(f"총 호출 {d2b.calls}회 / 과거 진행 위치: {CURSOR.read_text().strip() if CURSOR.exists() else '-'} · 공개수의 {NEGO_CURSOR.read_text().strip() if NEGO_CURSOR.exists() else '-'}")


if __name__ == "__main__":
    main()
