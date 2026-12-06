import asyncio
import json
import logging
from datetime import datetime, timedelta
from urllib.parse import urlencode

from pyodide.http import pyfetch
from workers import Response, WorkerEntrypoint

import berth_notifier


async def fetch_board_html(target_date):
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/124.0.0.0 Safari/537.36"
        ),
        "Referer": berth_notifier.URL,
    }

    initial_response = await pyfetch(berth_notifier.URL, headers=headers)
    if not initial_response.ok:
        raise RuntimeError(
            f"인천항 페이지 초기 요청 실패: HTTP {initial_response.status}"
        )

    cookie = initial_response.headers.get("set-cookie")
    if cookie:
        headers["Cookie"] = cookie.split(";", 1)[0]

    post_url = berth_notifier.URL.split("?", 1)[0]
    headers.update(
        {
            "Origin": "https://scon.icpa.or.kr",
            "Content-Type": "application/x-www-form-urlencoded",
        }
    )
    body = urlencode(
        {
            "currentPageNo": "1",
            "menuKey": "19",
            "recordCountPerPage": "20",
            "searchTermCd": "",
            "searchStartDt": target_date.isoformat(),
            "searchEndDt": (target_date + timedelta(days=7)).isoformat(),
        }
    )
    response = await pyfetch(
        post_url,
        method="POST",
        headers=headers,
        body=body,
    )
    if not response.ok:
        raise RuntimeError(f"인천항 페이지 조회 실패: HTTP {response.status}")
    return await response.text()


async def send_discord_webhooks(webhook_url, payloads):
    for index, payload in enumerate(payloads, start=1):
        response = await pyfetch(
            webhook_url,
            method="POST",
            headers={"Content-Type": "application/json"},
            body=json.dumps(payload, ensure_ascii=False),
        )
        if not response.ok:
            response_body = await response.text()
            raise RuntimeError(
                f"Discord 웹훅 발송 실패 ({index}/{len(payloads)}): "
                f"HTTP {response.status}: {response_body}"
            )
        if index < len(payloads):
            await asyncio.sleep(berth_notifier.WEBHOOK_SEND_DELAY_SEC)


async def run_worker(webhook_url):
    if not webhook_url:
        raise RuntimeError("Cloudflare secret DISCORD_WEBHOOK_URL이 설정되지 않았습니다.")

    logging.basicConfig(level=logging.INFO)
    execution_date = datetime.now(berth_notifier.KST).date()
    berth_date = execution_date + timedelta(days=1)
    logging.info(
        "실행 시작 | 실행일=%s | 선석배정 조회일=%s",
        execution_date,
        berth_date,
    )

    html = await fetch_board_html(berth_date)
    vessels = berth_notifier.parse_board_html(html)
    berthed_vessels = berth_notifier.filter_berthed_on_date(vessels, berth_date)
    grouped = berth_notifier.group_by_terminal(berthed_vessels)
    payloads = berth_notifier.build_discord_payloads(grouped, berth_date)
    logging.info("조회 선박 %d척, Discord 메시지 %d건", len(berthed_vessels), len(payloads))
    await send_discord_webhooks(webhook_url, payloads)


class Default(WorkerEntrypoint):
    async def fetch(self, request):
        return Response("Incheon berth notifier is running.")

    async def scheduled(self, controller, env, ctx):
        await run_worker(env.DISCORD_WEBHOOK_URL)
