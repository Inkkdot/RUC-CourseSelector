"""纯 API 初始化与目标课程构造（1:1 复现 student.choice.center.positive.major.elective.js basicSet）。"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from .client import BrowserSessionCourseClient, _number
from .models import Availability, CourseTarget
from .query_session import QuerySession, QueryTemplate


DEFAULT_ORIGIN = "https://jw.ruc.edu.cn"
DEFAULT_SEMESTER = "2026-2027-2"
DEFAULT_ENTRY = "c13528fd0000WH"
DEFAULT_STAGE = "c13529590000WJ"
DEFAULT_EMPTY_CONDITIONS = (
    "QZDATASOFTJddJJVIJY29uZGl0aW9uR3JvdXAlMjIlM0ElNUIlN0IlMjJsaW5rJTIyJTNBJTIyYW5kJTIyJTJDJTIy"
    "Y29uZGl0aW9uJTIyJTNBJTVCJTVEJTdEyTTECTTE"
)

_WEEK_NAMES_ZH = {
    "1": "星期一",
    "2": "星期二",
    "3": "星期三",
    "4": "星期四",
    "5": "星期五",
    "6": "星期六",
    "7": "星期日",
}


def build_base_headers(token: str, cookie: str | None = None) -> dict[str, str]:
    headers = {
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "Content-Type": "application/json",
        "TOKEN": token,
        "app": "PCWEB",
        "locale": "zh_CN",
        "userRoleCode": "student",
        "X-Requested-With": "XMLHttpRequest",
        "Origin": DEFAULT_ORIGIN,
        "Referer": f"{DEFAULT_ORIGIN}/Njw2017/student/student-choice-center/student-select-course.html",
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/136.0.0.0 Safari/537.36"
        ),
    }
    if cookie:
        headers["Cookie"] = cookie
    return headers


def parse_kbinfo_to_sksj(kbinfo: str | None) -> list[dict[str, Any]]:
    """按前端 analystsURL 逻辑把 kbinfo 字符串解析为 sksj 数组。"""
    if not kbinfo or not isinstance(kbinfo, str):
        return []
    result: list[dict[str, Any]] = []
    for chunk in kbinfo.split("~"):
        if not chunk:
            continue
        parts = chunk.split("@")
        zc = parts[0] if len(parts) > 0 else ""
        zcmx = parts[1] if len(parts) > 1 else ""
        slot = parts[2] if len(parts) > 2 else ""
        xq = slot[:1] if slot else ""
        jc = slot[1:] if len(slot) > 1 else ""
        kssj: int | str = ""
        jssj: int | str = ""
        if len(parts) > 5 and parts[5]:
            try:
                kssj = int(parts[5])
            except ValueError:
                kssj = parts[5]
        if len(parts) > 6 and parts[6]:
            try:
                jssj = int(parts[6])
            except ValueError:
                jssj = parts[6]
        if zc and xq and jc:
            jc_label = f"{jc[:2]}-{jc[-2:]}节" if len(jc) >= 2 else f"{jc}节"
            week_label = _WEEK_NAMES_ZH.get(xq, "")
            result.append(
                {
                    "zc": zc,
                    "zcmx": zcmx,
                    "kssj": kssj,
                    "jssj": jssj,
                    "xq": xq,
                    "jc": jc,
                    "name": f"{week_label} {jc_label} {zc}周".strip(),
                }
            )
    return result


def build_save_payload(
    course: dict[str, Any],
    zxxk_data: dict[str, Any],
    *,
    jczy013id: str,
    xkgl017id: str,
    xkgl019id: str,
    xklbbh: str,
    blls_zy_id: str,
    kclb_mapper: str,
    sfjcxskbcode: str = "1",
    xxklbcode: str = "",
) -> dict[str, Any]:
    """1:1 复现 student.choice.center.positive.major.elective.js basicSet() 的 saveStuXkByRmdx 提交体。"""
    xkkz = zxxk_data.get("xkkzMap") if isinstance(zxxk_data.get("xkkzMap"), dict) else {}
    skls_raw = course.get("skls_name")
    if isinstance(skls_raw, dict):
        skls_obj = skls_raw
    else:
        teacher_list = [t for t in str(skls_raw).split(",") if t] if skls_raw else []
        skls_obj = {
            "jczy010id": course.get("jczy010id"),
            "jczy013id": jczy013id,
            "queryFlag": "2",
            "kkgl004id": course.get("id"),
            "name": teacher_list,
        }

    return {
        "xkcscode7": xkkz.get("xkcscode7"),
        "kkdwbh": course.get("kkdwbh"),
        "xkfl": [],
        "tzdlb_name": course.get("tzdlb_name"),
        "xkfs_name": xkkz.get("xkfs_name"),
        "kkdw_name": course.get("kkdw_name"),
        "skls_name": skls_obj,
        "jczy007ids": course.get("jczy007ids"),
        "jczy003id": course.get("kkdwid"),
        "kcbh": course.get("kcbh"),
        "ktmc_name": course.get("ktmc_name"),
        "kcxz_name": course.get("kcxz_name"),
        "kcmc_name": course.get("kcmc_name"),
        "kcxz": course.get("kcxzcode"),
        "xq_name": course.get("xq_name"),
        "id": course.get("id"),
        "jczy013id": jczy013id,
        "zxs": str(course["zxs"]) if course.get("zxs") is not None else "",
        "zxf": str(course["zxf"]) if course.get("zxf") is not None else "",
        "zc": course.get("zc"),
        "kcdl": course.get("kcdlcode"),
        "kclb": course.get("kclbcode"),
        "khfs": course.get("khfscode"),
        "kkgl00401id": course.get("xnkkgl00401id"),
        "szkclb": course.get("szkclbcode"),
        "falb": "1",
        "xkfsid": xkkz.get("xkfscode"),
        "xkgl017id": xkkz.get("xkgl017id") or xkgl017id,
        "xkgl019id": xkgl019id,
        "isTqxd": zxxk_data.get("isTqxd"),
        "xkzy": "",
        "trz": "",
        "yyBfb": course.get("yyBfb"),
        "yyjf": course.get("yyjf"),
        "tzdlb": course.get("tzdlbcode"),
        "jczy010id": course.get("jczy010id"),
        "pyfa01201id": course.get("pyfa01201id"),
        "skfscode": course.get("skfscode"),
        "skfs_name": course.get("skfs_name"),
        "sksj": parse_kbinfo_to_sksj(course.get("kbinfo")),
        "xkcscode1": sfjcxskbcode,
        "xkcscode23": xkkz.get("xkcscode23"),
        "sfglymkccode": False,
        "sfglctkccode": False,
        "kclbMapper": course.get("kclbMapper") or kclb_mapper,
        "xklbbh": xklbbh,
        "bllsZyId": blls_zy_id,
        "isSxrz": "",
        "language": "zh",
        "xxklbcode": xxklbcode,
    }


def make_seed_session(token: str, cookie: str | None = None, *, origin: str = DEFAULT_ORIGIN) -> QuerySession:
    """用仅有的 (TOKEN, Cookie) 构造最小种子会话供 bootstrap / check 使用。"""
    headers = build_base_headers(token, cookie)
    list_url = (
        f"{origin}/resService/jwxtpt/v1/xsd/stuCourseCenterController/findKcInfoByflByRmdx"
        "?resourceCode=XSMH0303"
        "&apiCode=jw.xsd.courseCenter.controller.StuCourseCenterController.findKcInfoByflByRmdx"
    )
    save_url = (
        f"{origin}/resService/jwxtpt/v1/xsd/stuCourseCenterController/saveStuXkByRmdx"
        "?resourceCode=XSMH0303"
        "&apiCode=jw.xsd.courseCenter.controller.StuCourseCenterController.saveStuXkByRmdx"
    )
    seed_body = json.dumps(
        {
            "jczy013id": DEFAULT_SEMESTER,
            "xkfl": [],
            "xklbbh": "16",
            "xkgl017id": DEFAULT_ENTRY,
            "xkgl019id": DEFAULT_STAGE,
            "bllsZyId": "",
            "kclbCodeMapper": "1",
            "page": {"pageIndex": 0, "pageSize": 0, "conditions": DEFAULT_EMPTY_CONDITIONS},
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return QuerySession(
        templates={"1": QueryTemplate(url=list_url, body=seed_body, headers=dict(headers))},
        submit_template=QueryTemplate(url=save_url, body="", headers=dict(headers)),
    )


def parse_codes(raw_values: list[str] | tuple[str, ...] | None) -> tuple[str, ...]:
    """将多个 --code 参数（支持逗号/空格分隔）清洗并保序去重。"""
    if not raw_values:
        return ()
    result: list[str] = []
    seen: set[str] = set()
    for raw in raw_values:
        for part in str(raw).replace(",", " ").replace("，", " ").split():
            code = part.strip()
            if not code:
                continue
            key = code.lower()
            if key not in seen:
                seen.add(key)
                result.append(code)
    return tuple(result)


async def bootstrap_session_and_search(
    client: BrowserSessionCourseClient,
    *,
    jczy013id: str = DEFAULT_SEMESTER,
    xkgl017id: str = DEFAULT_ENTRY,
    xkgl019id: str = DEFAULT_STAGE,
    category_keyword: str | None = None,
    course_keyword: str | None = None,
    course_codes: tuple[str, ...] = (),
) -> dict[str, Any]:
    """只读调用 findZxxkByEntry + findXsxkjdByOne + findKcInfoByflByRmdx 构造完整会话与候选目标。"""
    origin = client.query_session.origin() or DEFAULT_ORIGIN
    sample = client.query_session.submit_template or next(
        iter(client.query_session.templates.values())
    )
    base_headers = dict(sample.headers)

    zxxk_url = (
        f"{origin}/resService/jwxtpt/v1/xsd/stuCourseCenterController/findZxxkByEntry"
        "?resourceCode=XSMH0303"
        "&apiCode=jw.xsd.courseCenter.controller.StuCourseCenterController.findZxxkByEntry"
    )
    zxxk_body = json.dumps(
        {
            "jczy013id": jczy013id,
            "xkgl017id": xkgl017id,
            "xkgl019id": xkgl019id,
            "language": "zh",
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )
    status, _hdrs, raw = await asyncio.to_thread(
        client._post_with_headers, QueryTemplate(zxxk_url, zxxk_body, base_headers), None
    )
    if status != 200:
        raise RuntimeError(f"findZxxkByEntry 返回 HTTP {status}")
    zxxk_resp = json.loads(raw)
    if not isinstance(zxxk_resp, dict) or str(zxxk_resp.get("errorCode") or "") != "success":
        raise RuntimeError(f"findZxxkByEntry 失败：{zxxk_resp}")
    zxxk_data = zxxk_resp.get("data") or {}
    blls_list = zxxk_data.get("bllsList") or []
    blls_zy_id = str(blls_list[0].get("jczy005id") or "") if blls_list else ""
    show_xklb = zxxk_data.get("showXklbList") or []
    xklbbh = str(show_xklb[0].get("xklbbh") or "16") if show_xklb else "16"

    list_url = (
        f"{origin}/resService/jwxtpt/v1/xsd/stuCourseCenterController/findKcInfoByflByRmdx"
        "?resourceCode=XSMH0303"
        "&apiCode=jw.xsd.courseCenter.controller.StuCourseCenterController.findKcInfoByflByRmdx"
    )
    save_url = (
        f"{origin}/resService/jwxtpt/v1/xsd/stuCourseCenterController/saveStuXkByRmdx"
        "?resourceCode=XSMH0303"
        "&apiCode=jw.xsd.courseCenter.controller.StuCourseCenterController.saveStuXkByRmdx"
    )

    def _make_list_tpl(kclb_code: str, xxklbcode: str | None = None) -> QueryTemplate:
        body_obj: dict[str, Any] = {
            "jczy013id": jczy013id,
            "xkfl": [],
            "xklbbh": xklbbh,
            "xkgl017id": xkgl017id,
            "xkgl019id": xkgl019id,
            "bllsZyId": blls_zy_id,
            "kclbCodeMapper": kclb_code,
            "page": {
                "pageIndex": 0,
                "pageSize": 0,
                "conditions": DEFAULT_EMPTY_CONDITIONS,
            },
        }
        if xxklbcode:
            body_obj["xxklbcode"] = xxklbcode
        return QueryTemplate(
            url=list_url,
            body=json.dumps(body_obj, ensure_ascii=False, separators=(",", ":")),
            headers=dict(base_headers),
        )

    probe_tpl = _make_list_tpl("1")
    categories = await client.fetch_stage_categories(probe_tpl)

    selected_cats = categories
    if category_keyword:
        kw = category_keyword.strip()
        filtered = [c for c in categories if kw in str(c.get("label") or "")]
        if filtered:
            selected_cats = filtered

    templates: dict[str, QueryTemplate] = {}
    matches: list[tuple[CourseTarget, dict[str, Any]]] = []
    category_courses: list[dict[str, Any]] = []
    normalized_codes = parse_codes(course_codes)
    wanted_codes = {c.lower() for c in normalized_codes}
    matched_codes: set[str] = set()
    matches_by_code: dict[str, int] = {c: 0 for c in normalized_codes}
    seen_target_keys: set[str] = set()
    kw_c = course_keyword.strip() if course_keyword else ""

    for cat in selected_cats:
        code = str(cat.get("kclbCodeMapper") or "").strip()
        sub = str(cat.get("xxklbcode") or "").strip() or None
        label = str(cat.get("label") or code)
        if not code:
            continue
        tpl_key = f"{code}:{sub}" if sub else code
        tpl = _make_list_tpl(code, sub)
        snap = await client.fetch_category(tpl)
        if snap.status is not Availability.AVAILABLE:
            continue
        templates[tpl_key] = tpl
        sfjcxskb = "1"
        if isinstance(snap.raw_response, dict) and isinstance(snap.raw_response.get("data"), dict):
            sfjcxskb = str(snap.raw_response["data"].get("sfjcxskbcode") or "1")
        for course in snap.courses:
            c_name = str(course.get("kcmc_name") or "")
            kt_name = str(course.get("ktmc_name") or "")
            kcbh = str(course.get("kcbh") or "").strip()
            kth = str(course.get("kth") or "").strip()
            teaching_class_id = str(course.get("id") or course.get("kkgl004id") or "").strip()
            sksj_list = parse_kbinfo_to_sksj(course.get("kbinfo"))
            time_str = " / ".join(item["name"] for item in sksj_list)
            xkrs = _number(course.get("xkrs"))
            xxrs = _number(course.get("xxrs"))
            summary = {
                "category_label": label,
                "kclb_code": code,
                "xxklbcode": sub or "",
                "course_name": c_name,
                "class_name": kt_name,
                "teaching_class_id": teaching_class_id,
                "kcbh": kcbh,
                "kth": kth,
                "teachers": str(course.get("skls_name") or ""),
                "time": time_str,
                "campus": str(course.get("xq_name") or ""),
                "xkrs": xkrs,
                "xxrs": xxrs,
            }
            if category_keyword and category_keyword.strip() in label:
                category_courses.append(summary)
            if not wanted_codes and not kw_c:
                continue
            hit_lower: set[str] = set()
            if wanted_codes:
                course_ids = {
                    val.lower()
                    for val in (kcbh, kth, teaching_class_id, str(course.get("kkgl004id") or "").strip())
                    if val
                }
                hit_lower = wanted_codes & course_ids
                if not hit_lower:
                    continue
            if kw_c and kw_c not in c_name and kw_c not in kt_name:
                continue
            save_payload = build_save_payload(
                course,
                zxxk_data,
                jczy013id=jczy013id,
                xkgl017id=xkgl017id,
                xkgl019id=xkgl019id,
                xklbbh=xklbbh,
                blls_zy_id=blls_zy_id,
                kclb_mapper=code,
                sfjcxskbcode=sfjcxskb,
                xxklbcode=sub or "",
            )
            target = CourseTarget.from_payload(save_payload)
            if target.key in seen_target_keys:
                continue
            seen_target_keys.add(target.key)
            if hit_lower:
                matched_codes.update(hit_lower)
                for orig_code in normalized_codes:
                    if orig_code.lower() in hit_lower:
                        matches_by_code[orig_code] += 1
            matches.append((target, summary))

    if not templates and categories:
        first_code = str(categories[0].get("kclbCodeMapper") or "1").strip()
        first_sub = str(categories[0].get("xxklbcode") or "").strip() or None
        first_key = f"{first_code}:{first_sub}" if first_sub else first_code
        templates[first_key] = _make_list_tpl(first_code, first_sub)

    unmatched_codes = [c for c in normalized_codes if c.lower() not in matched_codes]
    submit_template = QueryTemplate(url=save_url, body="", headers=dict(base_headers))
    return {
        "query_session": QuerySession(templates=templates, submit_template=submit_template),
        "categories": categories,
        "category_courses": category_courses,
        "matches": matches,
        "unmatched_codes": unmatched_codes,
        "matches_by_code": matches_by_code,
        "blls_zy_id": blls_zy_id,
        "xklbbh": xklbbh,
    }
