"""Pure routing policy for owner-authored customer replies."""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum


class OwnerReplyRoute(StrEnum):
    ORDINARY_REPLY = "ordinary_reply"
    FORMAL_QUOTE_REQUIRED = "formal_quote_required"


class OwnerReplyCommitment(StrEnum):
    PRICE = "price"
    CURRENCY = "currency"
    PAYMENT_TERMS = "payment_terms"
    QUOTE_VALIDITY = "quote_validity"


@dataclass(frozen=True, slots=True)
class OwnerReplyPolicyDecision:
    route: OwnerReplyRoute
    commitments: tuple[OwnerReplyCommitment, ...]

    @property
    def requires_formal_quote(self) -> bool:
        return self.route is OwnerReplyRoute.FORMAL_QUOTE_REQUIRED

    @property
    def allows_ordinary_reply(self) -> bool:
        return self.route is OwnerReplyRoute.ORDINARY_REPLY


_EXPLICIT_PRICE = re.compile(
    r"(?:unit\s+price|total\s+price|quoted?\s+price|quote\s+amount|"
    r"final\s+offer|offer|rate|cost|amount)"
    r"(?:\s*(?:is|at|[:：]))?\s*[¥￥$€£]?\s*\d|"
    r"\d(?:[\d,.]*\d)?\s*(?:元|块)(?:\s*/\s*(?:件|个|套|批))?",
    re.IGNORECASE,
)
_CHINESE_NUMBER_CHARS = "零〇一二两三四五六七八九十百千万亿点"
_CHINESE_NUMBER = rf"[{_CHINESE_NUMBER_CHARS}]+"
_CURRENCYLESS_AMOUNT = (
    rf"(?:\d(?:[\d,.]*\d)?(?![\d,.])|"
    rf"{_CHINESE_NUMBER}(?![{_CHINESE_NUMBER_CHARS}]))"
)
_CURRENCYLESS_LABELED_PRICE = re.compile(
    rf"(?:单价|总价|价格|报价|金额|合计)"
    rf"(?:\s*(?:为|是|约(?:为)?|暂定(?:为)?|按|暂估|预计|[:：]))?"
    rf"\s*{_CURRENCYLESS_AMOUNT}(?!\s*(?:件|个|套|批))",
    re.IGNORECASE,
)
_CURRENCYLESS_UNIT_PRICE_PROMISE = re.compile(
    rf"(?:按|做到|给到|报(?:到|为|的是)?|报价(?:为)?|开到)"
    rf".{{0,8}}?{_CURRENCYLESS_AMOUNT}"
    r"\s*/\s*(?:件|个|套|批)",
    re.IGNORECASE,
)
_CURRENCYLESS_BARE_PRICE_PROMISE = re.compile(
    rf"(?:(?:按|做到|给到|报到|开到)\s*{_CURRENCYLESS_AMOUNT}"
    r"(?!\s*(?:件|个|套|批|台|支|只|张))|"
    rf"{_CURRENCYLESS_AMOUNT}\s*(?:可以|能|可|就可以|也可以)\s*做)",
    re.IGNORECASE,
)
_ENGLISH_CURRENCYLESS_UNIT_PRICE_PROMISE = re.compile(
    r"\b(?:we\s+)?can\s+(?:do|make|offer)\s+"
    r"\d(?:[\d,.]*\d)?\s*(?:/\s*|per\s+)"
    r"(?:piece|unit|set|batch)\b",
    re.IGNORECASE,
)
_ENGLISH_NUMBER_WORD = (
    r"(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|"
    r"twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|"
    r"nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|"
    r"hundred|thousand)(?:[-\s]+(?:zero|one|two|three|four|five|six|"
    r"seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|"
    r"sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|"
    r"sixty|seventy|eighty|ninety|hundred|thousand))*"
)
_PER_UNIT_PRICE = re.compile(
    rf"(?:\d(?:[\d,.]*\d)?|{_ENGLISH_NUMBER_WORD})\s*"
    r"(?:/\s*(?:piece|unit|item|set|batch)|per\s+(?:piece|unit|item|set|batch)|"
    r"apiece|each|a\s+pop)\b",
    re.IGNORECASE,
)
_ENGLISH_HISTORICAL_PRICE_COMMITMENT = re.compile(
    r"(?:(?:keep|hold|maintain|honou?r|match|use|continue\s+with)\s+"
    r"(?:the\s+)?(?:same|previous|last|old|original|agreed)?\s*"
    r"(?:price|quote|rate)|"
    r"(?:price|quote|rate)\s+(?:stays?|remains?|is)\s+"
    r"(?:the\s+same|unchanged))\b",
    re.IGNORECASE,
)
_ENGLISH_WRITTEN_PRICE_COMMITMENT = re.compile(
    rf"(?:(?:price|quote|offer|rate|amount|total)\b.{{0,12}}?"
    rf"{_ENGLISH_NUMBER_WORD}\b|"
    rf"(?:settle|agree)\s+(?:it\s+)?(?:at|for)\s+{_ENGLISH_NUMBER_WORD}\b|"
    rf"{_ENGLISH_NUMBER_WORD}\s+(?:works\s+for\s+us|is\s+(?:fine|okay|ok))\b)",
    re.IGNORECASE,
)
_CHINESE_WRITTEN_PRICE_COMMITMENT = re.compile(
    rf"(?:(?:按|算|做到|给到|报到|开到)\s*{_CHINESE_NUMBER}|"
    rf"{_CHINESE_NUMBER}\s*(?:没问题|可以做|能做|这单可以接))",
    re.IGNORECASE,
)
_PRICE_REFERENCE_ACCEPTANCE = re.compile(
    r"(?:(?:(?:这个|该|上述|当前|客户说的|你说的)?(?:价格|报价|价))"
    r".{0,8}(?:可以|没问题|接受|同意|就按|照这个|不变|可以安排)|"
    r"按(?:你|客户).{0,6}(?:说的)?(?:价格|报价|价)(?:做|执行|安排)?|"
    r"(?:price|quote|rate)\s+(?:is\s+)?"
    r"(?:fine|okay|ok|acceptable|accepted|agreed|works?)"
    r"(?:\s*[,;，；]?\s*(?:proceed|go\s+ahead|start|arrange))?|"
    r"(?:accept|agree\s+to|approve)\s+(?:the\s+)?(?:price|quote|rate))",
    re.IGNORECASE,
)
_HISTORICAL_PRICE_COMMITMENT = re.compile(
    r"(?:(?:按|沿用|延续|维持|保持).{0,8}"
    r"(?:上次|此前|之前|原来|历史).{0,4}(?:报价|价格|单价|价)|"
    r"(?:沿用|延续|维持|保持|照旧).{0,8}(?:原价|报价|价格|单价)|"
    r"(?:报价|价格|单价|原价).{0,8}(?:不变|照旧|沿用|延续|维持|保持))",
    re.IGNORECASE,
)
_CURRENCY = re.compile(
    r"(?:人民币|美元|美金|欧元|英镑|日元|港币|澳元|加元|新加坡元|韩元|台币|"
    r"(?:CNY|RMB|USD|EUR|GBP|JPY|HKD|AUD|CAD|SGD|CHF|NZD|KRW|TWD|THB|MYR)\b|"
    r"currency\s+(?:will\s+be|is|:)\s*[A-Z]{3}\b|"
    r"dollars?|yuan|renminbi|[¥￥$€£])",
    re.IGNORECASE,
)
_CURRENCY_AMOUNT = re.compile(
    r"(?:(?:CNY|RMB|USD|EUR|GBP|JPY|HKD)\s*\d(?:[\d,.]*\d)?|"
    r"[¥￥$€£]\s*\d(?:[\d,.]*\d)?|"
    r"\d(?:[\d,.]*\d)?\s*(?:CNY|RMB|USD|EUR|GBP|JPY|HKD)\b)",
    re.IGNORECASE,
)
_CHINESE_CURRENCY_AMOUNT = re.compile(
    r"[零〇一二两三四五六七八九十百千万亿"
    r"壹贰叁肆伍陆柒捌玖拾佰仟萬億]+\s*(?:元|圆|塊|块)"
)
_ENGLISH_WRITTEN_CURRENCY_AMOUNT = re.compile(
    rf"\b{_ENGLISH_NUMBER_WORD}\s+(?:dollars?|yuan|renminbi)\b",
    re.IGNORECASE,
)
_DISCOUNT_COMMITMENT = re.compile(
    rf"(?:(?:discount|price\s+(?:goes?|comes?)\s+down|lower\s+the\s+price)"
    rf".{{0,16}}(?:\d+(?:\.\d+)?\s*%|{_ENGLISH_NUMBER_WORD}\s+percent)|"
    rf"(?:\d+(?:\.\d+)?\s*%|{_ENGLISH_NUMBER_WORD}\s+percent)"
    r".{0,12}(?:discount|off)|"
    rf"(?:take|give)\s+(?:you\s+)?(?:\d+(?:\.\d+)?\s*%|"
    rf"{_ENGLISH_NUMBER_WORD}\s+percent)\s+off|"
    r"(?:优惠|折扣|降价|价格\s*(?:下调|降低)|单价\s*(?:下调|降低))"
    r".{0,8}\d+(?:\.\d+)?\s*%|"
    rf"(?:打|给你)\s*(?:{_CHINESE_NUMBER}|\d+(?:\.\d+)?)\s*折|"
    rf"优惠\s*(?:{_CHINESE_NUMBER}|\d+(?:\.\d+)?)\s*个?点)",
    re.IGNORECASE,
)
_PAYMENT_TERMS = re.compile(
    r"(?:(?:付款|支付)(?:方式|条件)\s*(?:为|是|按|[:：])\s*\S{1,40}|"
    r"预付款|预付\s*\d+(?:\.\d+)?\s*%|"
    r"(?:\d+(?:\.\d+)?\s*%|全款)\s*预付|定金|尾款|余款|"
    r"月结\s*\d*\s*天?|账期\s*\d*\s*天?|货到付款|款到(?:后|发货)|"
    r"对公转账|银行转账|微信支付|支付宝(?:付款|支付)?|现金(?:结算|付款|支付)?|"
    r"先款后货|发货前付清|(?:payment\s+terms?|net\s*\d+|deposit|prepaid|"
    r"balance\s+due|T\s*/\s*T|L\s*/\s*C)\b)",
    re.IGNORECASE,
)
_QUOTE_VALIDITY = re.compile(
    r"(?:(?:报价|价格).{0,12}(?:有效期|有效至|有效到|有效截止|"
    r"\d+\s*天(?:内)?有效|有效\s*(?:一|两|二|三|四)\s*(?:周|个月)|"
    r"(?:保留|维持)\s*(?:\d+|[一二两三四五六七八九十百]+)\s*(?:天|周|个月))|"
    r"(?:quote|price).{0,16}(?:valid(?:ity)?(?:\s+(?:for|until))?|"
    r"expires?(?:\s+(?:on|tomorrow|today))?))",
    re.IGNORECASE,
)

_ARABIC_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
_CHINESE_WRITTEN_NUMBER_TOKEN = re.compile(
    r"[零〇一二两三四五六七八九十百千万亿点]{2,}"
)
_ENGLISH_WRITTEN_NUMBER_TOKEN = re.compile(
    rf"\b{_ENGLISH_NUMBER_WORD}\b",
    re.IGNORECASE,
)
_SAFE_NON_PRICE_NUMBER_CONTEXTS = (
    re.compile(
        r"(?:数量|交期|批量|第|版本|图纸第|共|quantity|qty|delivery|lead\s*time|"
        r"version|revision|rev\.?|page)\s*(?:为|是|约|[:：#-])?\s*"
        r"\d+(?:[.,]\d+)*\s*"
        r"(?:件|个|套|批|台|支|只|张|页|处|项|孔|天|日|周|月|年|小时|分钟|秒|版|"
        r"pieces?|items?|units?|sets?|batches?|pages?|days?|weeks?|months?|years?|"
        r"hours?|minutes?|seconds?)?",
        re.IGNORECASE,
    ),
    re.compile(
        r"\d+(?:[.,]\d+)*\s*"
        r"(?:件|个|套|批|台|支|只|张|页|处|项|孔|天|日|周|月|年|小时|分钟|秒|版|级|"
        r"pieces?|items?|units?|sets?|batches?|pages?|days?|weeks?|months?|years?|"
        r"hours?|minutes?|seconds?|mm|cm|m|μm|um|kg|g|%)"
        r"(?=$|[^A-Za-z0-9_])",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:[ØΦRC#]\s*\d+(?:[.,]\d+)*(?:[A-Za-z]\d+)?"
        r"(?:\s*[x×]\s*\d+(?:[.,]\d+)*)*|"
        r"M\s*\d+(?:[.,]\d+)*(?:\s*[x×]\s*\d+(?:[.,]\d+)*)?"
        r"(?:\s*\(P\s*\d+(?:[.,]\d+)*\))?(?:-\d+[A-Za-z])?|"
        r"Ra\s*\d+(?:[.,]\d+)*|材料\s*(?:为|是)?\s*\d{4}(?:-T\d+)?|"
        r"alloy\s*\d{4}(?:-T\d+)?|\d{4}(?:-T\d+)?\s*(?:铝合金|合金|alloy)|"
        r"\d{4}-T\d+|\d+D)(?=$|[^A-Za-z0-9_])",
        re.IGNORECASE,
    ),
    re.compile(
        r"材料\s*(?:用|为|是|按)?\s*[A-Za-z0-9.+/-]+|"
        r"material\s*(?:is|:)?\s*[A-Za-z0-9.+/-]+",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:HRC|HRB|HV|HB)\s*\d+(?:\s*[-~～]\s*\d+)?|"
        r"(?:孔配合|轴配合|配合)?\s*[Hh]\d+|"
        r"(?:NPT|G|R|Rc)\s*\d+\s*/\s*\d+|"
        r"(?:±|\+/-)\s*\d+(?:[.,]\d+)?|"
        r"\d+(?:[.,]\d+)?\s*±\s*\d+(?:[.,]\d+)?|"
        r"(?:平面度|同轴度|圆度|垂直度|平行度|位置度|跳动|公差|粗糙度)"
        r"\s*(?:为|是|按图纸)?\s*\d+(?:[.,]\d+)?|"
        r"\d+(?:[.,]\d+)?\s*[-~～]\s*\d+(?:[.,]\d+)?\s*"
        r"(?:mm|cm|m|μm|um|kg|g)|"
        r"\d+(?:[.,]\d+)?\s*°|"
        r"\d+(?:[.,]\d+)?\s*(?:℃|°C|rpm|r/min|mm/min|m/min|hz|"
        r"N\s*[·.]?\s*m|MPa|kPa|Pa|bar|目|h)|"
        r"[tT]\s*=\s*\d+(?:[.,]\d+)?|"
        r"\d+\s*:\s*\d+|"
        r"\d+(?:[.,]\d+)?\s*(?:轴|-axis\b)|"
        r"(?:上午|下午|晚上)\s*\d+(?:[.,]\d+)?\s*点|"
        r"V\d+(?:[.,]\d+)*|"
        r"Q\d+[A-Za-z]?/\d{3,4}[A-Za-z]?|Q\d+[A-Za-z]?|"
        r"\d{1,4}(?:-\d+)?(?:PH|Cr|Mn|Mo|Ni|Ti|Si|Al|Cu)[A-Za-z0-9-]*",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:图号|drawing\s*(?:number|no\.?))?\s*"
        r"(?:DWG|VMC|HMC|CNC|ISO|DIN|JIS|ASTM|ASME|RAL|GB/T)"
        r"\s*[-A-Za-z0-9./:]+",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b[A-Z]{2,}(?:[-_]?\d+)+(?:[-_.][A-Z0-9]+)*"
        r"(?=$|[^A-Za-z0-9_])",
        re.IGNORECASE,
    ),
    re.compile(
        r"\d+(?:[.,]\d+)*\s*[x×]\s*\d+(?:[.,]\d+)*"
        r"(?:\s*[x×]\s*\d+(?:[.,]\d+)*)?(?:\s*(?:mm|cm|m|μm|um))?\b",
        re.IGNORECASE,
    ),
    re.compile(r"\b\d{4}[-/.]\d{1,2}[-/.]\d{1,2}\b"),
    re.compile(r"\d{4}年\d{1,2}月\d{1,2}日"),
    re.compile(
        rf"(?:第\s*)?{_CHINESE_NUMBER}\s*"
        r"(?:件|个|套|批|台|支|只|张|页|处|项|孔|天|日|周|月|年|小时|分钟|秒|"
        r"版|轴|条|个?问题)",
    ),
    re.compile(
        rf"(?:quantity|qty|delivery|lead\s*time|version|revision|rev\.?|page)"
        rf"\s*(?:is|:|#|-)?\s*{_ENGLISH_NUMBER_WORD}\b|"
        rf"\b{_ENGLISH_NUMBER_WORD}\s+(?:more\s+)?"
        r"(?:pieces?|items?|units?|sets?|batches?|pages?|days?|weeks?|months?|years?|"
        r"hours?|minutes?|seconds?|versions?|revisions?|questions?|axes?)\b",
        re.IGNORECASE,
    ),
)


def _has_unclassified_numeric_content(body: str) -> bool:
    """Fail closed when a number cannot be proved to be non-commercial.

    Customer-facing machining replies legitimately contain quantities, dates,
    dimensions and drawing identifiers.  Those typed contexts are explicitly
    accepted; every other Arabic number is treated as a possible price rather
    than relying on an ever-growing list of price phrases.
    """

    safe_spans = tuple(
        match.span()
        for pattern in _SAFE_NON_PRICE_NUMBER_CONTEXTS
        for match in pattern.finditer(body)
    )
    numeric_tokens = [*_ARABIC_NUMBER.finditer(body)]
    numeric_tokens.extend(_CHINESE_WRITTEN_NUMBER_TOKEN.finditer(body))
    numeric_tokens.extend(
        match
        for match in _ENGLISH_WRITTEN_NUMBER_TOKEN.finditer(body)
        if " " in match.group() or "-" in match.group()
    )
    return any(
        not any(start <= match.start() and match.end() <= end for start, end in safe_spans)
        for match in numeric_tokens
    )


class OwnerReplyPolicy:
    """Classify whether a reply must use the reviewed formal-quote route."""

    def evaluate(self, body: str) -> OwnerReplyPolicyDecision:
        commitments: list[OwnerReplyCommitment] = []
        payment_terms = _PAYMENT_TERMS.search(body) is not None
        quote_validity = _QUOTE_VALIDITY.search(body) is not None
        if (
            _EXPLICIT_PRICE.search(body)
            or _CURRENCYLESS_LABELED_PRICE.search(body)
            or _CURRENCYLESS_UNIT_PRICE_PROMISE.search(body)
            or _CURRENCYLESS_BARE_PRICE_PROMISE.search(body)
            or _ENGLISH_CURRENCYLESS_UNIT_PRICE_PROMISE.search(body)
            or _PER_UNIT_PRICE.search(body)
            or _HISTORICAL_PRICE_COMMITMENT.search(body)
            or _ENGLISH_HISTORICAL_PRICE_COMMITMENT.search(body)
            or _ENGLISH_WRITTEN_PRICE_COMMITMENT.search(body)
            or _CHINESE_WRITTEN_PRICE_COMMITMENT.search(body)
            or _PRICE_REFERENCE_ACCEPTANCE.search(body)
            or _DISCOUNT_COMMITMENT.search(body)
            or _CURRENCY_AMOUNT.search(body)
            or _CHINESE_CURRENCY_AMOUNT.search(body)
            or _ENGLISH_WRITTEN_CURRENCY_AMOUNT.search(body)
            or (
                not payment_terms
                and not quote_validity
                and _has_unclassified_numeric_content(body)
            )
        ):
            commitments.append(OwnerReplyCommitment.PRICE)
        if (
            _CURRENCY.search(body)
            or re.search(r"\d\s*(?:元|块)", body)
            or _CHINESE_CURRENCY_AMOUNT.search(body)
        ):
            commitments.append(OwnerReplyCommitment.CURRENCY)
        if payment_terms:
            commitments.append(OwnerReplyCommitment.PAYMENT_TERMS)
        if quote_validity:
            commitments.append(OwnerReplyCommitment.QUOTE_VALIDITY)
        frozen = tuple(commitments)
        return OwnerReplyPolicyDecision(
            route=(
                OwnerReplyRoute.FORMAL_QUOTE_REQUIRED
                if frozen
                else OwnerReplyRoute.ORDINARY_REPLY
            ),
            commitments=frozen,
        )
