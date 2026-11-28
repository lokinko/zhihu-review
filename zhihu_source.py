"""Read-only Zhihu Open Platform adapter and a deterministic demo source."""

import json
import re
import time
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html import escape
from http.client import HTTPException
from math import ceil
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


_ORIGIN = "https://developer.zhihu.com"
_QUOTA_GROUPS = ("user_data", "creator")
_URL_PATTERNS = {
    "answer": ("www.zhihu.com", re.compile(r"/(?:question/[0-9]+/)?answer/([0-9]+)/?")),
    "article": ("zhuanlan.zhihu.com", re.compile(r"/p/([0-9]+)/?")),
}
_MESSAGES = {
    "auth": "知乎 Access Secret 无效或缺少接口权限。",
    "quota": "知乎接口额度已达到上限。",
    "rate": "知乎接口请求过于频繁，请稍后重试。",
    "unavailable": "知乎作品正文不可用或归属无法确认。",
    "transient": "暂时无法读取知乎开放平台响应，请稍后重试。",
    "blocked": "知乎接口拒绝了本次请求。",
    "invalid": "知乎作品链接、列表记录或请求参数无效。",
}


class SourceError(Exception):
    def __init__(self, kind, message=None, retry_after=None):
        self.kind = kind
        self.message = _MESSAGES[kind] if message is None else message
        self.retry_after = retry_after
        super().__init__(self.message)


class _NoRedirects(HTTPRedirectHandler):
    def http_error_302(self, req, fp, code, msg, headers):
        return None

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302


def _url_and_token(url, kind):
    if not isinstance(kind, str) or kind not in _URL_PATTERNS or not isinstance(url, str):
        raise SourceError("invalid")
    if any(ord(character) < 32 or ord(character) == 127 for character in url):
        raise SourceError("invalid")
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        raise SourceError("invalid") from None
    host, pattern = _URL_PATTERNS[kind]
    match = pattern.fullmatch(parts.path)
    if parts.scheme != "https" or parts.netloc.lower() not in (host, f"{host}:443") or not match:
        raise SourceError("invalid")
    return f"https://{host}{parts.path.rstrip('/')}", match[1]


def parse_content_url(url, kind):
    """Return the URL's exact numeric token as a string."""
    return _url_and_token(url, kind)[1]


def _integer(value):
    if type(value) is int:
        return value
    if isinstance(value, str) and re.fullmatch(r"-?[0-9]+", value):
        try:
            return int(value)
        except ValueError:
            pass
    return None


def _count(value):
    number = _integer(value)
    return number if number is not None and number >= 0 else None


def _text(value):
    return value if isinstance(value, str) else ""


def normalize_item(item, kind):
    """Normalize one list record without rounding IDs or fetching its URL."""
    if not isinstance(item, dict) or item.get("ContentType", kind) != kind:
        raise SourceError("invalid")
    url, token = _url_and_token(item.get("Url"), kind)
    created_at = _count(item.get("CreatedAt"))
    if created_at is None:
        raise SourceError("invalid")
    return {
        "id": f"{kind}:{token}",
        "token": token,
        "kind": kind,
        "title": _text(item.get("Title")),
        "url": url,
        "created_at": created_at,
        "summary": _text(item.get("Summary")),
        "likes": _count(item.get("LikeCount")) or 0,
        "comments": _count(item.get("CommentCount")) or 0,
        "favorites": _count(item.get("FavoriteCount")) or 0,
    }


def _listing_args(kind, offset, limit):
    if not isinstance(kind, str) or kind not in _URL_PATTERNS or type(limit) is not int or not 1 <= limit <= 50:
        raise SourceError("invalid")
    if offset is None:
        return "0"
    if type(offset) is int and offset >= 0:
        return str(offset)
    if isinstance(offset, str) and offset:
        return offset
    raise SourceError("invalid")


def _retry_after(value):
    if value is None:
        return None
    value = value.strip()
    seconds = _count(value)
    if seconds is not None:
        return seconds
    try:
        when = parsedate_to_datetime(value)
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        return max(0, ceil(when.timestamp() - time.time()))
    except (ValueError, OverflowError, OSError):
        return None


def _mentions_quota(message):
    message = _text(message).casefold()
    return any(hint in message for hint in (
        "quota", "daily limit", "daily call", "daily request", "per-day limit", "per day",
        "配额", "额度", "日上限", "日限额", "每日", "今日调用", "当日调用", "单日调用", "次数上限",
    ))


def _business_error(code, message, detail):
    if code == 10001:
        return "unavailable" if detail else "invalid"
    if code == 30001:
        return "quota" if _mentions_quota(message) else "rate"
    return {20001: "auth", 30002: "quota", 30003: "blocked", 90001: "transient"}.get(code)


def _http_error(status, detail):
    if status in (401, 403):
        return "auth"
    if status == 429:
        return "rate"
    if status in (404, 410) and detail:
        return "unavailable"
    if status in (400, 422):
        return "invalid"
    return "transient"


class ZhihuSource:
    """Use an Access Secret to read the account's own open-platform data.

    An injected opener can be a callable or a urllib opener with an open method.
    """

    def __init__(self, secret, *, opener=None):
        self._secret = secret
        if opener is None:
            opener = build_opener(_NoRedirects())
        self._open = opener if callable(opener) else opener.open

    def _get(self, path, query, *, detail=False):
        if not isinstance(self._secret, str) or not re.fullmatch(r"[!-~]+", self._secret):
            raise SourceError("auth")
        request = Request(
            f"{_ORIGIN}{path}?{urlencode(query, safe=',')}",
            headers={
                "Authorization": f"Bearer {self._secret}",
                "X-Request-Timestamp": str(int(time.time())),
                "Accept": "application/json",
                "Content-Type": "application/json",
            },
            method="GET",
        )
        try:
            try:
                response = self._open(request, timeout=10)
            except HTTPError as error:
                response = error
            with response:
                status = getattr(response, "status", None) or getattr(response, "code", 200)
                final_url = getattr(response, "geturl", request.get_full_url)()
                if 300 <= status < 400 or (final_url and final_url != request.full_url):
                    raise SourceError("blocked")
                headers = getattr(response, "headers", None)
                retry_after = _retry_after(headers.get("Retry-After")) if headers is not None else None
                try:
                    payload = json.loads(response.read())
                except (ValueError, TypeError, RecursionError):
                    payload = None
        except (OSError, HTTPException, UnicodeError):
            raise SourceError("transient") from None

        envelope = payload if isinstance(payload, dict) else {}
        code = _integer(envelope.get("Code"))
        if status == 200 and code == 0:
            return envelope.get("Data")
        kind = _business_error(code, envelope.get("Message"), detail)
        if kind is None and status == 429 and _mentions_quota(envelope.get("Message")):
            kind = "quota"
        raise SourceError(kind or _http_error(status, detail), retry_after=retry_after)

    def validate(self):
        self.listing("answer", "0", limit=1)

    def quota(self):
        data = self._get("/api/v1/quota", {"APIIDs": ",".join(_QUOTA_GROUPS)})
        if not isinstance(data, list):
            raise SourceError("transient")
        balances = {}
        for row in data:
            if isinstance(row, dict) and row.get("APIID") in _QUOTA_GROUPS:
                remaining = _integer(row.get("RemainingQuota"))
                if remaining is not None:
                    balances[row["APIID"]] = remaining
        return balances

    def listing(self, kind, offset, limit=50):
        offset = _listing_args(kind, offset, limit)
        data = self._get("/api/v1/user/contents", {
            "ContentType": kind, "SortField": "ts", "SortOrder": "desc", "Limit": limit, "Offset": offset,
        })
        if not isinstance(data, dict):
            raise SourceError("transient")
        items = data.get("Items")
        paging = data.get("Paging")
        if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
            raise SourceError("transient")
        if not isinstance(paging, dict) or type(paging.get("IsEnd")) is not bool:
            raise SourceError("transient")
        end = paging["IsEnd"]
        next_offset = paging.get("NextOffset")
        if type(next_offset) is int:
            next_offset = str(next_offset)
        return {
            "items": items,
            "end": end,
            "next_offset": None if end else _text(next_offset) or None,
            "total": _count(paging.get("Totals")),
        }

    def detail(self, url, kind, token):
        url, url_token = _url_and_token(url, kind)
        if url_token != token:
            raise SourceError("invalid")
        # This endpoint enforces ownership for the Access Secret. Verify the returned work too.
        data = self._get("/api/v1/user/content_detail", {"ContentUrl": url}, detail=True)
        if not isinstance(data, dict) or data.get("ContentType") != kind or data.get("IsOwner") is False:
            raise SourceError("unavailable")
        returned_token = data.get("ContentToken")
        if type(returned_token) is int:
            returned_token = str(returned_token)
        if returned_token != token:
            raise SourceError("unavailable")
        try:
            returned_url_token = parse_content_url(data.get("Url", url), kind)
        except SourceError:
            raise SourceError("unavailable") from None
        body = _text(data.get("Body"))
        if returned_url_token != token or not body.strip():
            raise SourceError("unavailable")
        return {"body": body, "title": _text(data.get("Title"))}


# Age in days, kind, title, likes/comments/favorites, and the original demo text.
_DEMO_WORKS = (
    (1, "answer", "做了三个月读书笔记，什么格式最容易坚持？", (127, 18, 91), (
        "我现在只留下原文页码、自己的疑问和一个能尝试的动作。上周读城市史，记下了菜场迁移前后的公交站。这周骑车去核对时，发现书里没提到小学门口也换了站牌。",
        "每次最多写半页。周日重看时，如果某条记不清出处就补页码，如果行动已经完成就写一句结果。两个月下来留下二十几条，其中五条成了能发给朋友的路线。",
    )),
    (4, "article", "离线优先的个人项目，怎样处理两台设备的冲突", (182, 27, 145), (
        "我做了一份家里的工具借用清单，平板和手机都要能在地下室修改。第一次用最后写入覆盖，结果一台设备填的归还日期被另一台补写的备注抹掉了。",
        "后来我用两个版本号区分设备本地的修改与最近一次同步，再按字段做三方合并。两端都改了同一个归还日期时，界面把两个日期和设备名放在一起，由使用者选一个。",
        "测试时先让两台设备断网，再换着顺序恢复连接。增加一个回归用例，确认重复提交同一条修改不会再生成一份借用记录。",
    )),
    (9, "answer", "怎样用周末时间调查一条街的无障碍情况？", (93, 24, 76), (
        "先画一条从公交站到目的地入口的实际路线。我和朋友带着卷尺走了两次，一次赶早市，一次选店铺已经收摊的时候。早上的斜坡带经常被货箱挡住，晚上同一个斜坡却完全能走。",
        "我们给每个点拍一张能看清上下文的照片，标明时间，记录有没有不绕远的替代路线。最后把两处最难绕行的位置交给社区，一周后摊主一起挪出了通道。",
    )),
    (17, "article", "给旧小区画一张树荫地图", (241, 39, 170), (
        "午后从小区门口去菜店，我试着只走有树荫的一侧。短短八百米，有四个路口要折回。这张图最初是给膝盖不好的邻居找夏天散步线路用的。",
        "我在两个晴天用手机每隔半小时拍一次四个路口，把树冠影子的范围描到纸上。把照片时间写在画的旁边以后，我们发现阴影可连成一条早上路线和一条傍晚路线。",
        "共享版加上长椅和饮水点，打印件留在活动室。有人补了雨后积水的位置，正好给下一次走访添了两个问题。",
    )),
    (29, "answer", "小团队值得为每次产品决策写记录吗？", (117, 16, 102), (
        "值得记下代价高或隔一阵就要重新讨论的决定。我们给每份记录留一页，写清楚当时的限制、试过的方案和下次验证日期。比如客服导出任务的数据量暂时很小，可以先每天做一次。",
        "月底遇到大客户要求当天清单时，我们拿这页重新看用户量和队列等待。记录里有原始算式，所以十分钟就找到该改的是交付频率。",
    )),
    (45, "article", "家庭用电记录里，哪些数字可以用来行动", (87, 11, 64), (
        "连续两个周末，我在相同时间抄电表，顺手记下几件耗电大的电器什么时候开关。厨房一连三天做饭的用电曲线很高，冰箱除霜造成的跳跃则很短。",
        "我把电热水器改成洗澡前加热，随后两周和前一周相比，可见的峰值时段有所变化。要判断有没有省电，得再记至少一段气温相近的时期，家里来客或出门也要标在表里。",
    )),
    (58, "answer", "学数据分析时，第一个完整练习可以做什么？", (162, 21, 133), (
        "选一个你知道大致答案的问题。我用家附近公共自行车的借还记录算每小时可用车的机会，先手工抽了三个站点核对。最早的版本把还车时刻误当作借车时刻，只有晚上才会露馅。",
        "写一份能重跑的记录，交代每一行代表什么、缺失值怎么处理，以及图里最低的那根柱子用了多少条记录。请同事照着说明重新生成图，比自己多做三张图更容易发现问题。",
    )),
    (76, "article", "从两周试运行看共享菜谱的版本管理", (66, 14, 52), (
        "同一道锅贴，外婆家的版本用生馅，我的版本先炒香菇。最初两人直接改同一个文件，过了一周就说不清发给表弟的是哪一版。",
        "后来每次试验只改一项，版本名保留修改日期和改的是面皮还是馅，失败的也写出来。有个版本让锅底太快变干，再看备注才知道液体减了一半，火力也同时开大了。",
        "一周一次合并比较有价值的改动，保留被替换的版本。两周够把十四次试做归成三份家里常做的配方。",
    )),
    (101, "answer", "图书馆自习座常常满，怎么估算哪天什么时候去？", (79, 12, 44), (
        "我连续三周每次到馆时数同一层在用的座位，把没开放的区单独记下来。雨天和开学周各有一次数据，也标清楚了。周二上午看起来最空，但那段只记了两次。",
        "用每周同一时段的观测做比较，再到另一层抽查。后来发现二楼插座区早到的优势很大，三楼靠窗区午后也常有空位。对自己只带一本书的人，两条建议都用得上。",
    )),
    (124, "article", "做一份邻里工具借用册，最先记录哪些事", (112, 23, 79), (
        "周末有人想借电钻时，群里每次都要重新找是谁家有。我先印了一页给五户试用，每件工具只填持有人、用途、可借时间和需要一起带走的小配件。",
        "用了两周才发现最常丢的是尺寸和交接记录。一把扳手挂回去后总少一个套筒，所以我画了配件轮廓，归还时接手的人对着看一遍。留一个简短的故障备注也能少打一通电话。",
    )),
    (151, "answer", "老街访谈里怎样核对不同人的记忆？", (104, 17, 73), (
        "两位店主对路口照相馆的关门时间各说一个年份。我和他们分别聊那几年还有哪些铺子，后来在修鞋铺的租约上找到同一地址，确定照相馆搬走与机器运走隔了半年。",
        "笔记里我会把听来的原话和根据照片、票据核实的部分分开写。找不到实物时保留两个说法，补写记忆里各自能串上的事情，下一轮访谈还能接着查。",
    )),
    (180, "article", "从供应商表格到定时报表的三个小改动", (139, 18, 121), (
        "库房每周五拼四家供应商的 Excel。最早有人在品名里补规格，脚本就把同一个货号当成了新货。我们选出三个习惯不同的历史文件做核对，再定下货号为匹配字段。",
        "我让程序先明确报出少了哪一列，保留完整的原始表，只把干净的合并结果发到共享盘。格式新增一列时不影响周报，重复货号则单独出清单交采购核对。",
        "上线前让两版报表并行两周。对着缺货数核过两次后才接定时运行，周四留半天给遇到异常的人复核。",
    )),
    (205, "answer", "通勤骑行怎么选出一条每天都愿意走的路？", (72, 13, 48), (
        "我把地图给的两条线和朋友推荐的小路各走三次。地图最短那条经过四个施工口，骑起来快，但遇到下班的人流就得推车。绕河的路稍长，上午开闸时有一段路面很滑。",
        "现在我在路口记换向次数、需要和汽车并线的位置以及雨天的水洼。工作日晚高峰默认走校园外的慢路，出发前发现下雨就换去路面排水较好的街道。",
    )),
    (400, "article", "老玻璃罐的瓶口尺寸，我是怎么量清楚的", (58, 9, 36), (
        "家里攒了六个玻璃罐，原来的铁盖都生了锈。第一次按外圈直径买了一组新盖，试过才知道螺纹布局也有差别，六个只配上两个。",
        "我用纸条取瓶口周长，再数螺纹和盖口凸点，结果写在罐底的贴纸上。把两套标准分开收，给剩下的两个罐子做了打孔透气的纸盖，用来装不怕潮的干花。",
    )),
)


class DemoSource:
    """Expose a stable set of fictional works dated before the selected end."""

    def __init__(self, end):
        beijing = timezone(timedelta(hours=8))
        if isinstance(end, datetime):
            if end.tzinfo is None:
                end = end.replace(tzinfo=beijing)
            end = end.timestamp()
        end = int(end)
        year = datetime.fromtimestamp(end, beijing).year
        year_start = int(datetime(year, 1, 1, tzinfo=beijing).timestamp())
        elapsed = end - year_start
        self._items = {"answer": [], "article": []}
        self._details = {}
        for index, (days, kind, title, metrics, paragraphs) in enumerate(_DEMO_WORKS):
            age = days * 86400
            if index < 4 and elapsed > 0:
                age = min(age, max(1, elapsed * (index + 1) // 5))
            token = str(9_000_000_000_000_000_000 + index + 1)
            url = f"https://www.zhihu.com/answer/{token}" if kind == "answer" else f"https://zhuanlan.zhihu.com/p/{token}"
            likes, comments, favorites = metrics
            self._items[kind].append({
                "ContentType": kind,
                "Url": url,
                "CreatedAt": end - age,
                "Title": title,
                "Summary": paragraphs[0].split("。", 1)[0] + "。",
                "LikeCount": likes,
                "CommentCount": comments,
                "FavoriteCount": favorites,
            })
            self._details[kind, token] = {
                "body": "".join(f"<p>{escape(paragraph)}</p>" for paragraph in paragraphs),
                "title": title,
            }

    def validate(self):
        return None

    def quota(self):
        return {group: 1000 for group in _QUOTA_GROUPS}

    def listing(self, kind, offset, limit=50):
        start = _count(_listing_args(kind, offset, limit))
        if start is None:
            raise SourceError("invalid")
        items = self._items[kind]
        stop = start + limit
        end = stop >= len(items)
        return {
            "items": [item.copy() for item in items[start:stop]],
            "end": end,
            "next_offset": None if end else str(stop),
            "total": len(items),
        }

    def detail(self, url, kind, token):
        if parse_content_url(url, kind) != token:
            raise SourceError("invalid")
        work = self._details.get((kind, token))
        if work is None:
            raise SourceError("unavailable")
        return work.copy()
