"""Pure policy for one user-selected UI Automation control in a normal window."""

from dataclasses import dataclass
import re
import unicodedata


@dataclass(frozen=True)
class Region:
    left: int
    top: int
    width: int
    height: int

    def contains(self, point):
        x, y = point
        return (
            self.left <= x < self.left + self.width
            and self.top <= y < self.top + self.height
        )

    def overlaps(self, other):
        return (
            self.left < other.left + other.width
            and other.left < self.left + self.width
            and self.top < other.top + other.height
            and other.top < self.top + self.height
        )


@dataclass(frozen=True)
class Selection:
    parent: int
    process: int
    birth: int
    handle: int
    focused: int
    client: Region
    dpi: int
    anchor: tuple[int, int]

    @property
    def identity(self):
        return (self.parent, self.process, self.birth)

    def validate(self, previous, *, foreground, visible, ordinary, unlocked, covered):
        if (
            not foreground
            or not visible
            or not ordinary
            or not unlocked
            or covered
            or not self.focused
            or not self.client.contains(self.anchor)
            or not 72 <= self.dpi <= 480
            or self.client.width * self.client.height > 8_500_000
            or (previous and self.identity != previous)
        ):
            raise ValueError("Hand back to user")


ROLES = {
    50004: "edit",
    50007: "item",
    50019: "tab",
    50020: "text",
    50024: "tree",
    50030: "document",
}
SENSITIVE = re.compile(
    r"dev.?tools|debugg|address.and.search|remote.?desktop|remote.?session|publish|download|execute|overwrite|remove|elevat|远程桌面|开发者工具|调试|发布|下载|执行|运行|覆盖|移除|openfish.{0,6}工作台|访问密钥|passphrase|密码框|password|passcode|credential|login|sign.?in|one.?time|credit.?card|payment|wallet|secret|api.?key|pin\b|token|authenticat|captcha|terminal|console|command|address.?bar|search.or.enter.address|power.?shell|checkout|purchase|log.?in|verify.your|omnibox|security|permission|administrator|install|delete|send\b|submit|upload|密码|密钥|口令|登录|登陆|支付|购买|付款|结算|转账|验证码|银行|凭据|安全|权限|管理员|终端|命令|地址栏|安装|删除|发送|提交|上传",
    re.I,
)


def classify(
    kind, labels, *, password, enabled, offscreen, focus, action, remote, empty=None
):
    role = ROLES.get(kind)
    if not role or password or not enabled or offscreen:
        raise ValueError("Unsupported control")
    if any(SENSITIVE.search(unicodedata.normalize("NFKC", s)) for s in labels):
        raise ValueError("Private or sensitive control")
    if remote and role not in ("edit", "text"):
        raise ValueError("Remote vision restricted to a single text control")
    if action == "fill" and (role != "edit" or not focus or empty is not True):
        raise ValueError("Requires a focused blank editor")
    if action == "click" and role not in ("edit", "tab", "item", "tree"):
        raise ValueError("Cannot click this control")
    if action == "observe" and role not in ("edit", "text"):
        raise ValueError("Select plain text for observation")
    if action.startswith("scroll") and role not in (
        "text",
        "item",
        "tree",
        "document",
        "edit",
    ):
        raise ValueError("Unsupported scroll region")
    return role


def crop(client, control, point):
    # Keep a small control-local area, even for full-page document providers.
    x, y = point
    if not control.contains(point) or not client.contains(point):
        raise ValueError("Outside control")
    left = max(client.left, control.left, x - 440)
    top = max(client.top, control.top, y - 180)
    right = min(client.left + client.width, control.left + control.width, x + 440)
    bottom = min(client.top + client.height, control.top + control.height, y + 180)
    if right - left < 40 or bottom - top < 18:
        raise ValueError("Control too small")
    return Region(left, top, right - left, bottom - top)


def allow_automatic(role, action, focus):
    if action in ("click", "fill") and role == "edit" and focus:
        return
    if action == "observe" and role in ("text", "edit"):
        return
    if action in ("scroll_up", "scroll_down") and role in ("text", "edit", "document"):
        return
    raise ValueError("Hand back unknown action")
