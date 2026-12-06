from __future__ import annotations

import logging
import os
import re
import sys
import time
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Iterable

from bs4 import BeautifulSoup

URL = "https://scon.icpa.or.kr/vescall/list.do?menuKey=19"
KST = timezone(timedelta(hours=9))
DT_PATTERN = re.compile(r"(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2})")
MAX_DISCORD_CHARS = 1900
WEBHOOK_SEND_DELAY_SEC = 0.4

KNOWN_TERMINALS: tuple[str, ...] = ("E1", "선광", "한진", "국제", "인천")

DEFAULT_BERTH_TERMINAL_MAP: dict[str, str] = {
    "01": "E1",
    "1": "국제",
    "2": "국제",
    "3": "국제",
    "4": "국제",
    "5": "국제",
    "1B": "인천",
    "2B": "인천",
    "A": "한진",
    "B": "한진",
    "C": "한진",
    "B1": "선광",
    "B2": "선광",
    "B3": "선광",
}

TERMINAL_ORDER: dict[str, int] = {
    "선광": 1,
    "한진": 2,
    "E1": 3,
    "국제": 4,
    "인천": 5,
}

logger = logging.getLogger("berth_notifier")


def setup_logging(verbose: bool = True) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
    )


@dataclass
class BerthVessel:
    no: str
    terminal: str
    berth: str
    voyage: str
    vessel_name: str
    bitt: str
    berth_dt: datetime | None
    berth_raw: str
    depart_dt: datetime | None
    depart_raw: str
    carrier: str
    discharge_van: str
    load_van: str
    is_scheduled_berth: bool


def parse_dt(raw_text: str) -> tuple[datetime | None, str, bool]:
    """'(2026-11-29 14:00)' 또는 '2026-11-29 06:30'에서 KST datetime과 예정 여부를 추출."""
    cleaned = " ".join(raw_text.split())
    if not cleaned:
        return None, "-", False

    is_scheduled = "(" in cleaned and ")" in cleaned
    match = DT_PATTERN.search(cleaned)
    if not match:
        return None, cleaned, is_scheduled

    dt_str = match.group(1)
    dt = datetime.strptime(dt_str, "%Y-%m-%d %H:%M").replace(tzinfo=KST)
    prefix = "(예정) " if is_scheduled else ""
    return dt, f"{prefix}{dt_str}", is_scheduled


def split_multiline_cell(td) -> tuple[str, str]:
    """<br> 또는 <p class='sub_txt'>로 나뉜 셀의 메인 값과 부가 값을 분리."""
    copied = BeautifulSoup(str(td), "html.parser").find("td")
    if copied is None:
        return "", ""
    sub = copied.find("p", class_="sub_txt")
    sub_text = " ".join(sub.get_text(" ", strip=True).split()) if sub else ""
    if sub:
        sub.decompose()
    main_text = " ".join(copied.get_text(" ", strip=True).split())
    return main_text, sub_text


def fetch_html(url: str = URL, target_date: date | None = None) -> str:
    import requests

    logger.info("페이지 요청 시작: %s", url)
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/124.0.0.0 Safari/537.36"
        ),
        "Referer": url,
    }

    if "list.do" in url:
        target_date = target_date or datetime.now(KST).date()
        session = requests.Session()
        post_url = url.split("?", 1)[0]
        session.get(url, headers=headers, timeout=30)
        resp = session.post(
            post_url,
            headers={**headers, "Origin": "https://scon.icpa.or.kr"},
            data={
                "currentPageNo": "1",
                "menuKey": "19",
                "recordCountPerPage": "20",
                "searchTermCd": "",
                "searchStartDt": target_date.isoformat(),
                "searchEndDt": (target_date + timedelta(days=7)).isoformat(),
            },
            timeout=30,
        )
    else:
        resp = requests.get(url, headers=headers, timeout=30)

    logger.info("HTTP 응답 상태: %s, 최종 URL: %s", resp.status_code, resp.url)
    resp.raise_for_status()

    if not resp.encoding or resp.encoding.lower() == "iso-8859-1":
        resp.encoding = resp.apparent_encoding or "utf-8"
    logger.debug("인코딩: %s, HTML 길이: %d bytes", resp.encoding, len(resp.text))
    return resp.text


def find_terminal_for_table(tbl) -> str:
    """상세 정보표 테이블 주변(부모/형제/조상)에서 터미널명을 탐색."""
    curr = tbl.parent
    for _ in range(5):
        if curr is None:
            break
        prev = curr.find_previous_sibling()
        steps = 0
        while prev is not None and steps < 6:
            txt = " ".join(prev.get_text(" ", strip=True).split())
            for term in KNOWN_TERMINALS:
                if re.search(rf"(?<![A-Za-z0-9가-힣]){re.escape(term)}(?![A-Za-z0-9가-힣])", txt):
                    return term
            prev = prev.find_previous_sibling()
            steps += 1
        curr = curr.parent
    return ""


def extract_berth_terminal_map_from_graphic(soup: BeautifulSoup) -> dict[str, str]:
    """선석배정현황(그래픽) 테이블에서 선석 코드와 터미널명 매핑을 추출."""
    mapping: dict[str, str] = {}
    graphic_tbl = None
    for tbl in soup.find_all("table"):
        cap = tbl.find("caption")
        if cap and "선석배정현황(그래픽)" in cap.get_text():
            graphic_tbl = tbl
            break

    if graphic_tbl is None:
        return mapping

    current_terminal = ""
    for tr in graphic_tbl.find_all("tr"):
        row_texts = [" ".join(c.get_text(" ", strip=True).split()) for c in tr.find_all(["th", "td"])]
        joined = " ".join(row_texts)
        for term in KNOWN_TERMINALS:
            if re.search(rf"(?<![A-Za-z0-9가-힣]){re.escape(term)}(?![A-Za-z0-9가-힣])", joined):
                current_terminal = term
                break

        if current_terminal:
            for cell in row_texts:
                if cell in DEFAULT_BERTH_TERMINAL_MAP:
                    mapping.setdefault(cell, current_terminal)

    logger.debug("그래픽 표 추출 선석-터미널 매핑: %s", mapping)
    return mapping


def normalize_table_text(raw_text: str) -> str:
    """목록 표 셀의 줄바꿈과 공백을 공백 하나로 정규화합니다."""
    return " ".join(raw_text.split())


def find_text_board(soup: BeautifulSoup):
    """선사 열을 포함한 실제 선석배정 텍스트 목록 tbody를 찾습니다."""
    for board in soup.select("div.table-board"):
        for tbody in board.select("table tbody"):
            for tr in tbody.find_all("tr", recursive=False):
                tds = tr.find_all("td", recursive=False)
                if len(tds) >= 12:
                    return tbody
    return None


def extract_text_board_carrier_map(soup: BeautifulSoup) -> dict[str, str]:
    """table-board의 항차와 선사명(tds[9])을 매핑합니다."""
    carrier_by_voyage: dict[str, str] = {}
    board = find_text_board(soup)
    if board is None:
        return carrier_by_voyage

    for tr in board.find_all("tr", recursive=False):
        tds = tr.find_all("td", recursive=False)
        if len(tds) < 10:
            continue

        voyage_main, voyage_sub = split_multiline_cell(tds[3])
        voyage = normalize_table_text(f"{voyage_main} {voyage_sub}".strip())
        carrier = normalize_table_text(tds[9].get_text(" ", strip=True))
        if voyage and carrier and carrier != "-":
            carrier_by_voyage[voyage] = carrier

    logger.debug("table-board 선사 매핑: %s", carrier_by_voyage)
    return carrier_by_voyage


def _extract_carrier_from_kv(
    kv: dict[str, str],
    vessel_name: str,
    voyage: str,
    carrier_by_voyage: dict[str, str] | None = None,
) -> str:
    """상세 정보표 키-값 또는 table-board 항차 매핑에서 실제 선사명을 추출합니다."""
    for key in ("선사", "선사명", "운항선사", "선사코드"):
        val = normalize_table_text(kv.get(key, ""))
        if val and val != "-":
            return val

    normalized_voyage = normalize_table_text(voyage)
    if carrier_by_voyage:
        carrier = carrier_by_voyage.get(normalized_voyage, "")
        if carrier:
            return carrier

    return "선사미상"


def parse_text_board_rows(soup: BeautifulSoup) -> list[BerthVessel]:
    """<div class='table-board'> 텍스트 목록 테이블(tds[9]=선사)을 파싱."""
    board = find_text_board(soup)
    if board is None:
        return []

    tr_list = board.find_all("tr", recursive=False)
    logger.info("table-board tbody 내 <tr> 개수: %d", len(tr_list))

    vessels: list[BerthVessel] = []
    for idx, tr in enumerate(tr_list, start=1):
        tds = tr.find_all("td", recursive=False)
        if len(tds) < 12:
            raw_tr_text = " ".join(tr.get_text(" ", strip=True).split())
            logger.debug("table-board tr#%d 건너뜀: td=%d개, 내용='%s'", idx, len(tds), raw_tr_text[:120])
            continue

        no = tds[0].get_text(" ", strip=True) or str(idx)
        terminal = tds[1].get_text(" ", strip=True) or "미지정"
        berth = tds[2].get_text(" ", strip=True) or "-"

        voyage_main, voyage_sub = split_multiline_cell(tds[3])
        voyage = normalize_table_text(f"{voyage_main} {voyage_sub}".strip())

        vessel_main, vessel_sub = split_multiline_cell(tds[5])
        if not vessel_main:
            continue

        berth_raw_cell = tds[6].get_text(" ", strip=True)
        depart_raw_cell = tds[8].get_text(" ", strip=True)

        berth_dt, berth_raw, is_sched_berth = parse_dt(berth_raw_cell)
        depart_dt, depart_raw, _ = parse_dt(depart_raw_cell)

        carrier = normalize_table_text(tds[9].get_text(" ", strip=True))
        if not carrier or carrier == "-":
            carrier = "선사미상"

        discharge_van = normalize_table_text(tds[10].get_text(" ", strip=True)) or "0"
        load_van = normalize_table_text(tds[11].get_text(" ", strip=True)) or "0"

        vessels.append(
            BerthVessel(
                no=no,
                terminal=terminal,
                berth=berth,
                voyage=voyage,
                vessel_name=vessel_main,
                bitt=vessel_sub,
                berth_dt=berth_dt,
                berth_raw=berth_raw,
                depart_dt=depart_dt,
                depart_raw=depart_raw,
                carrier=carrier,
                discharge_van=discharge_van,
                load_van=load_van,
                is_scheduled_berth=is_sched_berth,
            )
        )

    return vessels


def parse_detail_tables(soup: BeautifulSoup) -> list[BerthVessel]:
    """'선석배정현황 상세 정보표' 테이블들을 파싱."""
    detail_tables = [
        tbl
        for tbl in soup.find_all("table")
        if tbl.find("caption") and "선석배정현황 상세 정보표" in tbl.find("caption").get_text()
    ]
    logger.info("상세 정보표 <table> 개수: %d", len(detail_tables))

    graphic_map = extract_berth_terminal_map_from_graphic(soup)
    berth_to_terminal = {**DEFAULT_BERTH_TERMINAL_MAP, **graphic_map}
    carrier_by_voyage = extract_text_board_carrier_map(soup)

    vessels: list[BerthVessel] = []
    for idx, tbl in enumerate(detail_tables, start=1):
        kv: dict[str, str] = {}
        for tr in tbl.find_all("tr"):
            ths = tr.find_all("th")
            tds = tr.find_all("td")
            if len(ths) == len(tds) and len(ths) >= 1:
                for th, td in zip(ths, tds):
                    key = " ".join(th.get_text(" ", strip=True).split())
                    val = " ".join(td.get_text(" ", strip=True).split())
                    kv[key] = val

        vessel_name = kv.get("모선명", "")
        if not vessel_name:
            continue

        voyage = kv.get("모선항차(선박항차)", "")
        carrier = _extract_carrier_from_kv(kv, vessel_name, voyage, carrier_by_voyage)

        berth_side_raw = kv.get("선석/접안현", "") or kv.get("선석", "")
        if "/" in berth_side_raw:
            berth_code, side_part = [p.strip() for p in berth_side_raw.split("/", 1)]
        else:
            berth_code, side_part = berth_side_raw.strip(), ""

        berth_code = berth_code or "-"
        terminal = (
            kv.get("터미널", "").strip()
            or berth_to_terminal.get(berth_code, "")
            or find_terminal_for_table(tbl)
            or (f"선석 {berth_code}" if berth_code != "-" else "미지정")
        )
        berth_display = f"{berth_code} ({side_part})" if side_part else berth_code

        berth_raw_cell = kv.get("접안시간", "") or kv.get("접안(예정)일시", "")
        depart_raw_cell = kv.get("출항예정시간", "") or kv.get("출항(예정)일시", "")
        berth_dt, berth_raw, is_sched_berth = parse_dt(berth_raw_cell)
        depart_dt, depart_raw, _ = parse_dt(depart_raw_cell)

        qty_raw = kv.get("양하/적하/Shift", "")
        qty_parts = [p.strip() for p in qty_raw.split("/")] if qty_raw else []
        discharge_van = qty_parts[0] if len(qty_parts) > 0 else kv.get("양하수량(VAN)", "0")
        load_van = qty_parts[1] if len(qty_parts) > 1 else kv.get("적하수량(VAN)", "0")

        vessels.append(
            BerthVessel(
                no=str(idx),
                terminal=terminal,
                berth=berth_display,
                voyage=voyage,
                vessel_name=vessel_name,
                bitt=kv.get("Bitt(M)", ""),
                berth_dt=berth_dt,
                berth_raw=berth_raw,
                depart_dt=depart_dt,
                depart_raw=depart_raw,
                carrier=carrier,
                discharge_van=discharge_van,
                load_van=load_van,
                is_scheduled_berth=is_sched_berth,
            )
        )

    return vessels


def parse_board_html(html: str) -> list[BerthVessel]:
    """텍스트 목록 테이블(div.table-board)을 우선 파싱하고, 비어 있으면 상세 정보표로 파싱."""
    soup = BeautifulSoup(html, "html.parser")

    text_vessels = parse_text_board_rows(soup)
    if text_vessels:
        logger.info("텍스트 목록 테이블 기반 파싱 완료: %d척", len(text_vessels))
        return text_vessels

    detail_vessels = parse_detail_tables(soup)
    if detail_vessels:
        logger.info("상세 정보표 기반 파싱 완료: %d척", len(detail_vessels))
        return detail_vessels

    logger.warning("파싱 가능한 선박 데이터를 찾지 못했습니다.")
    return []


def filter_berthed_on_date(
    vessels: Iterable[BerthVessel],
    target_date: date,
) -> list[BerthVessel]:
    """선석배정 조회일 하루의 접안 또는 접안 예정 선박을 추출합니다."""
    day_start = datetime(target_date.year, target_date.month, target_date.day, 0, 0, tzinfo=KST)
    next_day_start = day_start + timedelta(days=1)
    logger.info(
        "필터 기준 기간(KST): %s ~ %s (익일 시작 전)",
        day_start.strftime("%Y-%m-%d %H:%M"),
        next_day_start.strftime("%Y-%m-%d %H:%M"),
    )

    matched: list[BerthVessel] = []
    for v in vessels:
        if v.berth_dt is None:
            logger.debug("제외 [%s - %s]: 접안일시 파싱 불가 (원본='%s')", v.terminal, v.vessel_name, v.berth_raw)
            continue

        arrived_before_next_day = v.berth_dt < next_day_start
        not_departed_before_start = v.depart_dt is None or v.depart_dt > day_start
        included = arrived_before_next_day and not_departed_before_start

        logger.debug(
            "판정 [%s | %s | %s (%s) | %s]: 접안=%s (<익일시작:%s), 출항=%s (>당일시작:%s) -> %s",
            v.terminal,
            v.berth,
            v.carrier,
            v.vessel_name,
            v.voyage,
            v.berth_dt.strftime("%Y-%m-%d %H:%M"),
            arrived_before_next_day,
            v.depart_dt.strftime("%Y-%m-%d %H:%M") if v.depart_dt else "없음",
            not_departed_before_start,
            "포함" if included else "제외",
        )

        if included:
            matched.append(v)

    matched.sort(key=lambda x: (TERMINAL_ORDER.get(x.terminal, 99), x.terminal, x.berth_dt or day_start, x.berth))
    logger.info(
        "선석배정 조회일(%s) 접안 대상 선박 수: %d척",
        target_date.isoformat(),
        len(matched),
    )
    return matched


def group_by_terminal(vessels: Iterable[BerthVessel]) -> dict[str, list[BerthVessel]]:
    grouped: dict[str, list[BerthVessel]] = defaultdict(list)
    for v in vessels:
        grouped[v.terminal].append(v)

    ordered = dict(
        sorted(grouped.items(), key=lambda pair: (TERMINAL_ORDER.get(pair[0], 99), pair[0]))
    )
    logger.info("터미널 그룹 수: %d개 (%s)", len(ordered), ", ".join(ordered.keys()) or "없음")
    return ordered


def _format_clock(raw_text: str) -> str:
    """접안·출항 시각에서 실제 시각과 예정 여부를 추출합니다."""
    cleaned = " ".join(raw_text.split())
    match = re.search(r"(\d{2}:\d{2})", cleaned)
    if not match:
        return "미정"
    return match.group(1)


def _berth_sort_key(berth: str) -> tuple:
    """선석을 자연스러운 순서로 정렬합니다."""
    parts = re.split(r"(\d+)", berth)
    return tuple(int(part) if part.isdigit() else part for part in parts)


def _build_vessel_lines(item: BerthVessel) -> list[str]:
    """선사, 선박, 항차와 접안·출항 타임라인을 한눈에 읽기 좋게 구성합니다."""
    carrier_label = item.carrier if item.carrier and item.carrier != "-" else "선사미상"
    berth_status = "🟡" if item.is_scheduled_berth else "🟢"

    berth_clock = _format_clock(item.berth_raw)
    berth_label = "접안 예정" if item.is_scheduled_berth else "접안"

    depart_is_scheduled = "(예정)" in item.depart_raw
    depart_status = "🟡" if depart_is_scheduled else "🔵"
    depart_clock = _format_clock(item.depart_raw)
    depart_label = "출항 예정" if depart_is_scheduled else "출항"

    voyage_info = f" · `{item.voyage}`" if item.voyage else ""
    bitt_info = f" · Bitt `{item.bitt}`" if item.bitt else ""

    return [
        f"• **{carrier_label}** · {item.vessel_name}{voyage_info}{bitt_info}",
        f"  {berth_status} {berth_label} `{berth_clock}` ━━━ {depart_status} {depart_label} `{depart_clock}` · 양하 {item.discharge_van} / 적하 {item.load_van}",
    ]


def build_discord_payloads(
    grouped: dict[str, list[BerthVessel]],
    target_date: date,
    max_chars: int = MAX_DISCORD_CHARS,
) -> list[dict]:
    """디스코드 웹훅 전송용 페이로드 목록 생성(2,000자 제한 대응 분할)."""
    total_count = sum(len(items) for items in grouped.values())
    date_label = target_date.strftime("%Y-%m-%d (%a)")
    header = f"**[인천항 선석배정현황 | {date_label}]** — 총 {total_count}척"

    if total_count == 0:
        empty_text = (
            f"**[인천항 선석배정현황 | {date_label}]**\n"
            "선석배정 조회일 기준 접안 대상 선박이 없습니다."
        )
        return [{"content": empty_text}]

    chunks: list[str] = []
    current_lines: list[str] = [header]

    for terminal, items in grouped.items():
        terminal_header = f"\n**[{terminal} 터미널]** ({len(items)}척)"
        candidate_lines = [terminal_header]

        berth_groups: dict[str, list[BerthVessel]] = defaultdict(list)
        for item in items:
            berth_groups[item.berth].append(item)

        for berth in sorted(berth_groups, key=_berth_sort_key):
            candidate_lines.append(f"\n**⚓ {berth}선석**")
            for item in berth_groups[berth]:
                candidate_lines.append("\n".join(_build_vessel_lines(item)))

        for line in candidate_lines:
            prospective = "\n".join(current_lines + [line])
            if len(prospective) > max_chars and len(current_lines) > 1:
                chunks.append("\n".join(current_lines))
                current_lines = [f"{header} (계속)", line]
            else:
                current_lines.append(line)

    if current_lines:
        chunks.append("\n".join(current_lines))

    return [{"content": text[:2000]} for text in chunks]


def _mask_webhook_url(url: str) -> str:
    if len(url) <= 24:
        return "***"
    return f"{url[:20]}...{url[-8:]}"


def get_discord_webhook_url() -> str:
    url = (
        os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
        or os.environ.get("MESSENGER_WEBHOOK_URL", "").strip()
        or os.environ.get("WEBHOOK_URL", "").strip()
    )
    if not url:
        raise RuntimeError(
            "디스코드 웹훅 URL 환경변수(DISCORD_WEBHOOK_URL)가 설정되지 않았습니다."
        )
    return url


def send_discord_webhooks(webhook_url: str, payloads: list[dict]) -> None:
    import requests

    total = len(payloads)
    logger.info("디스코드 웹훅 발송 시작 (%s, 총 %d건)", _mask_webhook_url(webhook_url), total)
    for idx, payload in enumerate(payloads, start=1):
        logger.info("디스코드 웹훅 발송 중 (%d/%d)...", idx, total)
        resp = requests.post(webhook_url, json=payload, timeout=15)
        logger.info("디스코드 웹훅 응답 상태 (%d/%d): %s", idx, total, resp.status_code)
        resp.raise_for_status()
        if idx < total and WEBHOOK_SEND_DELAY_SEC > 0:
            time.sleep(WEBHOOK_SEND_DELAY_SEC)


def run(target_date: date | None = None, dry_run: bool = False, verbose: bool = True) -> None:
    setup_logging(verbose=verbose)
    now_kst = datetime.now(KST)
    execution_date = target_date or now_kst.date()
    berth_date = execution_date + timedelta(days=1)
    logger.info(
        "실행 시작 | 현재 KST=%s | 실행일=%s | 선석배정 조회일=%s | dry_run=%s",
        now_kst.strftime("%Y-%m-%d %H:%M:%S"),
        execution_date,
        berth_date,
        dry_run,
    )

    html = fetch_html(URL, berth_date)
    all_vessels = parse_board_html(html)
    berthed_vessels = filter_berthed_on_date(all_vessels, berth_date)
    grouped = group_by_terminal(berthed_vessels)
    payloads = build_discord_payloads(grouped, berth_date)

    if dry_run:
        for idx, payload in enumerate(payloads, start=1):
            print(f"\n--- 디스코드 발송 미리보기 ({idx}/{len(payloads)}) ---")
            print(payload["content"])
        return

    webhook_url = get_discord_webhook_url()
    send_discord_webhooks(webhook_url, payloads)
    logger.info("디스코드 웹훅 발송 완료")


def _parse_cli_args(argv: list[str]) -> tuple[date | None, bool, bool]:
    is_dry = False
    is_quiet = False
    date_args: list[str] = []

    for arg in argv:
        if arg == "--dry-run":
            is_dry = True
        elif arg == "--quiet":
            is_quiet = True
        elif arg.startswith("--"):
            raise ValueError(f"알 수 없는 옵션입니다: {arg}")
        else:
            date_args.append(arg)

    if len(date_args) > 1:
        raise ValueError("조회 기준일은 하나만 지정할 수 있습니다. (형식: YYYY-MM-DD)")

    custom_date = datetime.strptime(date_args[0], "%Y-%m-%d").date() if date_args else None
    return custom_date, is_dry, is_quiet


if __name__ == "__main__":
    try:
        custom_date, is_dry, is_quiet = _parse_cli_args(sys.argv[1:])
        run(target_date=custom_date, dry_run=is_dry, verbose=not is_quiet)
    except Exception as exc:
        logger.exception("실행 실패: %s", exc)
        sys.exit(1)