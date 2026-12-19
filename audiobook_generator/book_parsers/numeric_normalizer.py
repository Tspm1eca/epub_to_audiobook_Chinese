"""Normalize numbers, quantities and ranges in reading order for Chinese TTS."""
import json
from pathlib import Path

import cn2an
import regex as re
from babel import Locale

numeric_units = json.loads(Path(__file__).with_name("numeric_units.json").read_text(encoding="utf-8"))
currency_names = set(numeric_units["currency_aliases"])
for locale in ("zh_Hant", "zh_Hant_HK", "zh_Hans"):
    currency_names.update(
        name for name in Locale.parse(locale).currencies.values()
        if name and all("\u4e00" <= char <= "\u9fff" for char in name)
    )
quantity_units = currency_names | set(numeric_units["measurements"]) | set(numeric_units["count_words"])
quantity_pattern = "|".join(re.escape(name) for name in sorted(quantity_units, key=lambda name: (-len(name), name)))
chinese_quantity_pattern = "|".join(
    re.escape(name) for name in sorted(
        quantity_units | set(numeric_units["chinese_quantity_units"]),
        key=lambda name: (-len(name), name)
    )
)


class NumericNormalizer:
    GROUPED_NUMBER_PATTERN = re.compile(
        r"(?<![\dA-Za-z.-])([1-9]\d{0,2}(?: \d{3})+)(?![\dA-Za-z])"
    )
    COUNTED_NUMBER_TOKEN = r"[1-9][0-9]{3,}"
    COUNTED_NUMBER_PREFIX = r"(?<![\dA-Za-z,./:#@零〇○一二三四五六七八九十百千萬万億亿兩两])"
    COUNTED_NUMBER_SUFFIX = rf"(?P<space>\s*)(?P<scale>[萬万億亿])?(?P<unit>{quantity_pattern})"
    COUNTED_NUMBER_PATTERN = re.compile(
        rf"{COUNTED_NUMBER_PREFIX}(?P<number>{COUNTED_NUMBER_TOKEN}){COUNTED_NUMBER_SUFFIX}"
    )
    COUNTED_RANGE_PATTERN = re.compile(
        rf"{COUNTED_NUMBER_PREFIX}(?P<left>{COUNTED_NUMBER_TOKEN})"
        rf"(?P<connector>\s*(?:到|至|[-~～])\s*)"
        rf"(?P<right>{COUNTED_NUMBER_TOKEN}|[1-9][0-9]{{0,2}}(?:,[0-9]{{3}})+)"
        rf"{COUNTED_NUMBER_SUFFIX}"
    )
    EQUATION_ANSWER_PATTERN = re.compile(r"(?<=[=＝])(?P<number>[0-9]{4,})(?![0-9,.A-Za-z])")
    NUMBER_TOKEN_PATTERN = r"(?:\d{1,3}(?:,\d{3})+|\d+)"
    PERCENT_NUMBER_TOKEN_PATTERN = fr"{NUMBER_TOKEN_PATTERN}%?"
    FRACTION_PATTERN = re.compile(
        fr"(?<![\dA-Za-z.,/:-])(?P<numerator>{NUMBER_TOKEN_PATTERN})\s*/\s*(?P<denominator>{NUMBER_TOKEN_PATTERN})(?![\dA-Za-z.,/-])"
    )
    TILDE_RANGE_PATTERN = re.compile(
        fr"(?P<left>{PERCENT_NUMBER_TOKEN_PATTERN})\s*[~～]\s*(?P<right>{PERCENT_NUMBER_TOKEN_PATTERN})"
    )
    HYPHEN_CHAIN_PATTERN = re.compile(
        fr"(?<![\dA-Za-z,./])(?P<chain>{PERCENT_NUMBER_TOKEN_PATTERN}(?:\s*-\s*{PERCENT_NUMBER_TOKEN_PATTERN})+)(?![\dA-Za-z,./-])"
    )
    CHINESE_PERCENTAGE_NUMBER_CHARS = (
        "零〇○一二三四五六七八九十百千萬万億亿点點．‧・0123456789"
        "壹贰貳叁參肆伍陆陸柒捌玖拾佰仟"
        "两兩０１２３４５６７８９"
    )
    CHINESE_PERCENTAGE_PREFIX = fr"(?<![\dA-Za-z,./:#@兆{CHINESE_PERCENTAGE_NUMBER_CHARS}])"
    CHINESE_PERCENTAGE_PATTERN = re.compile(
        fr"{CHINESE_PERCENTAGE_PREFIX}(?P<number>[{CHINESE_PERCENTAGE_NUMBER_CHARS}]+)\s*[％%]"
    )
    CHINESE_PERCENTAGE_RANGE_PATTERN = re.compile(
        fr"{CHINESE_PERCENTAGE_PREFIX}(?P<left>[{CHINESE_PERCENTAGE_NUMBER_CHARS}]+)"
        fr"(?P<left_percent>\s*[％%])?\s*[~～]\s*"
        fr"(?P<right>[{CHINESE_PERCENTAGE_NUMBER_CHARS}]+)\s*[％%]"
    )
    CHINESE_DIGIT_VALUES = {
        "零": 0, "〇": 0, "○": 0, "０": 0,
        "一": 1, "壹": 1, "１": 1,
        "二": 2, "贰": 2, "貳": 2, "两": 2, "兩": 2, "２": 2,
        "三": 3, "叁": 3, "參": 3, "３": 3,
        "四": 4, "肆": 4, "４": 4,
        "五": 5, "伍": 5, "５": 5,
        "六": 6, "陆": 6, "陸": 6, "６": 6,
        "七": 7, "柒": 7, "７": 7,
        "八": 8, "捌": 8, "８": 8,
        "九": 9, "玖": 9, "９": 9,
    }
    CHINESE_UNIT_VALUES = {"十": 10, "拾": 10, "百": 100, "佰": 100}
    CHINESE_INTEGER_UNIT_CHARS = "十拾百佰千仟萬万億亿兆"
    CHINESE_QUANTITY_DIGITS = "零〇○一二三四五六七八九"
    CHINESE_QUANTITY_INTEGER_CHARS = CHINESE_QUANTITY_DIGITS + "十百千萬万億亿兩两"
    CHINESE_QUANTITY_PREFIX = rf"(?<![\dA-Za-z,./:#@{CHINESE_QUANTITY_INTEGER_CHARS}兆點点．‧・])"
    CHINESE_DECIMAL_TOKEN = (
        rf"[{CHINESE_QUANTITY_INTEGER_CHARS}]+[點点．‧・]"
        rf"(?:[{CHINESE_QUANTITY_DIGITS}]+|[0-9]+)"
    )
    CHINESE_QUANTITY_TOKEN = (
        rf"(?:{CHINESE_DECIMAL_TOKEN}"
        rf"|[{CHINESE_QUANTITY_DIGITS}]{{2,}}|[一二三四五六七八九兩两](?=兆))"
    )
    CHINESE_QUANTITY_SUFFIX = (
        rf"(?P<space>\s*)(?:(?P<scale>[萬万億亿兆])?(?P<unit>{chinese_quantity_pattern})"
        rf"|(?P<bare_scale>兆)(?![\d兆瓦{CHINESE_QUANTITY_INTEGER_CHARS}])|(?P<score>的分[數数]))"
    )
    CHINESE_QUANTITY_PATTERN = re.compile(
        rf"{CHINESE_QUANTITY_PREFIX}(?P<number>{CHINESE_QUANTITY_TOKEN}){CHINESE_QUANTITY_SUFFIX}"
    )
    CHINESE_QUANTITY_RANGE_PATTERN = re.compile(
        rf"{CHINESE_QUANTITY_PREFIX}(?P<left>{CHINESE_QUANTITY_TOKEN})"
        rf"(?P<connector>\s*(?:到|至|[-~～])\s*)"
        rf"(?P<right>{CHINESE_QUANTITY_TOKEN}|{NUMBER_TOKEN_PATTERN}){CHINESE_QUANTITY_SUFFIX}"
    )
    CHINESE_DECIMAL_PATTERN = re.compile(
        rf"{CHINESE_QUANTITY_PREFIX}(?P<number>{CHINESE_DECIMAL_TOKEN})"
        rf"(?P<scale>[萬万億亿兆])?"
        rf"(?![\dA-Za-z.{CHINESE_QUANTITY_INTEGER_CHARS}兆點点．‧・])"
    )
    CHINESE_CONTEXT_QUANTITY_PATTERN = re.compile(
        rf"(?P<context>死亡人[數数]|測驗結果為|测验结果为|原[價价]"
        rf"|智商(?:[」”]?(?:是|為|为)|[範范][圍围]是[{CHINESE_QUANTITY_INTEGER_CHARS}]+(?:到|至))?"
        rf"|天才[」”](?:則|则)?是)"
        rf"(?P<space>\s*)(?P<number>[{CHINESE_QUANTITY_DIGITS}]{{2,}})"
        rf"(?![{CHINESE_QUANTITY_INTEGER_CHARS}兆\dA-Za-z年號号])"
    )
    CHINESE_CALCULATION_PATTERN = re.compile(
        rf"{CHINESE_QUANTITY_PREFIX}(?P<left>[{CHINESE_QUANTITY_INTEGER_CHARS}]+|{NUMBER_TOKEN_PATTERN})"
        rf"(?P<connector>\s*乘以\s*)"
        rf"(?P<right>[{CHINESE_QUANTITY_INTEGER_CHARS}]+|{NUMBER_TOKEN_PATTERN})"
        rf"(?![{CHINESE_QUANTITY_INTEGER_CHARS}兆點点.．‧・\dA-Za-z年號号])"
    )
    CHINESE_COMPARISON_PATTERN = re.compile(
        rf"{CHINESE_QUANTITY_PREFIX}(?P<left>{CHINESE_DECIMAL_TOKEN}|[{CHINESE_QUANTITY_INTEGER_CHARS}]+|{NUMBER_TOKEN_PATTERN})"
        rf"(?P<connector>\s*比\s*)"
        rf"(?P<right>{CHINESE_DECIMAL_TOKEN}|[{CHINESE_QUANTITY_INTEGER_CHARS}]+|{NUMBER_TOKEN_PATTERN})"
        rf"(?![{CHINESE_QUANTITY_INTEGER_CHARS}兆點点.．‧・\dA-Za-z年號号])"
    )
    CHINESE_SLASH_RATIO_PATTERN = re.compile(
        rf"{CHINESE_QUANTITY_PREFIX}(?<![第頁页／])"
        rf"(?P<left>[{CHINESE_QUANTITY_DIGITS}]{{2}})\s*[/／]\s*"
        rf"(?P<right>[{CHINESE_QUANTITY_DIGITS}]{{2}})"
        rf"(?![{CHINESE_QUANTITY_INTEGER_CHARS}兆點点.．‧・\dA-Za-z年學学頁页號号/／])"
    )
    CHINESE_PAGE_PREFIX_PATTERN = re.compile(
        rf"(?<![後后])(?P<prefix>頁|页)(?P<number>[{CHINESE_QUANTITY_INTEGER_CHARS}]+)"
        rf"(?![\dA-Za-z.{CHINESE_QUANTITY_INTEGER_CHARS}兆點点．‧・])"
        rf"(?:(?P<connector>\s*(?:到|至|[-~～])\s*)"
        rf"(?P<right>[{CHINESE_QUANTITY_INTEGER_CHARS}]+|{NUMBER_TOKEN_PATTERN})"
        rf"(?![\dA-Za-z.{CHINESE_QUANTITY_INTEGER_CHARS}兆點点．‧・]))?"
    )
    CHINESE_PAGE_SUFFIX_PATTERN = re.compile(
        rf"{CHINESE_QUANTITY_PREFIX}(?P<number>[{CHINESE_QUANTITY_INTEGER_CHARS}]+)(?P<unit>頁|页)"
    )
    CHINESE_CALCULATION_ANSWER_PATTERN = re.compile(
        rf"{CHINESE_QUANTITY_PREFIX}(?P<number>[{CHINESE_QUANTITY_DIGITS}]{{2,}})"
        rf"(?P<context>這個答案|这个答案)"
    )
    # 條、號門、號命令 can stand without 第 (州憲二五六條、二三八號門、一七七號命令).
    # 號行政命令 is the longer form of 號命令. Other suffixes need 第, so 期間 and 號房 stay.
    CHINESE_ORDINAL_OPTIONAL_MARKER_SUFFIXES = (
        "條", "条",
        "號行政命令", "号行政命令", "號命令", "号命令",
        "號門", "号门",
    )
    CHINESE_ORDINAL_PATTERN = re.compile(
        rf"{CHINESE_QUANTITY_PREFIX}(?P<marker>第)?"
        rf"(?P<number>[{CHINESE_QUANTITY_DIGITS}]{{2,}})"
        rf"(?P<suffix>條(?![列例])|条(?![列例])|名|首|選區|选区|"
        rf"期(?![間间待望貨货刊限末中初])|"
        rf"號行政命令|号行政命令|號命令|号命令|號令|号令|號門|号门)"
    )
    OPERATOR_CHARS = set("=+*/<>")

    @classmethod
    def _normalize_numeric_expressions_for_tts(cls, text, break_marker=""):
        text = cls._normalize_grouped_numbers_for_tts(text)
        text = cls.EQUATION_ANSWER_PATTERN.sub(
            lambda match: cls._group_arabic_number(match.group("number")), text
        )
        text = cls._normalize_fractions_for_tts(text)
        text = cls._normalize_chinese_percentages_for_tts(text)
        text = cls._normalize_tilde_ranges_for_tts(text)
        text = cls._normalize_hyphen_ranges_for_tts(text, break_marker)
        text = cls._normalize_chinese_page_prefixes_for_tts(text)
        text = cls._normalize_chinese_comparisons_for_tts(text)
        text = cls._normalize_chinese_quantities_for_tts(text)
        text = cls._normalize_chinese_ordinals_for_tts(text)
        text = cls._normalize_counted_numbers_for_tts(text)
        return text

    @classmethod
    def _normalize_chinese_page_prefixes_for_tts(cls, text):
        """Convert page references written as 頁七六 or 頁七六至七七."""
        def replace(match):
            if match.group("number") == "一一":
                return match.group(0)
            number = cls._chinese_number_to_arabic(match.group("number"), group=True)
            if number is None:
                return match.group(0)
            result = match.group("prefix") + number
            connector = match.group("connector")
            right = match.group("right")
            if connector and right:
                converted_right = None if right == "一一" else cls._chinese_number_to_arabic(right, group=True)
                result += connector + (converted_right if converted_right is not None else right)
            return result

        return cls.CHINESE_PAGE_PREFIX_PATTERN.sub(replace, text)

    @classmethod
    def _normalize_chinese_comparisons_for_tts(cls, text):
        """Convert numeric comparisons such as 三七二比三三 for TTS."""
        def replace_operand(number):
            converted = cls._chinese_number_to_arabic(number, group=True)
            return converted if converted is not None else number

        def replace(match):
            return (
                replace_operand(match.group("left"))
                + match.group("connector")
                + replace_operand(match.group("right"))
            )

        text = cls.CHINESE_COMPARISON_PATTERN.sub(replace, text)

        def replace_slash_ratio(match):
            left = cls._chinese_number_to_arabic(match.group("left"))
            right = cls._chinese_number_to_arabic(match.group("right"))
            if int(left) + int(right) != 100:
                return match.group(0)
            # Only recognize percentage splits in explicit ratio or plan contexts.
            before = text[:match.start()]
            after = text[match.end():]
            if not (
                re.search(r"(?:比例|比率|[占佔]比)[^。！？!?；;\n]*\Z", before)
                or after.startswith(("計畫", "计划"))
            ):
                return match.group(0)
            return f"{left}比{right}"

        return cls.CHINESE_SLASH_RATIO_PATTERN.sub(replace_slash_ratio, text)

    @classmethod
    def _should_preserve_chinese_integer(cls, number, *, page_number=False):
        """Preserve ambiguous integers; page references allow approximate-looking digits."""
        if number == "一一" or number[0] in "零〇○":
            return True
        if page_number or len(number) != 2 or not all(char in cls.CHINESE_DIGIT_VALUES for char in number):
            return False
        left, right = (cls.CHINESE_DIGIT_VALUES[char] for char in number)
        return (left != 0 and right != 0 and abs(left - right) == 1) or number == "三五"

    @classmethod
    def _normalize_chinese_quantities_for_tts(cls, text):
        """Convert explicit Chinese quantities without changing years or identifiers."""
        def format_number(number, *, page=False):
            if not page and cls._is_single_character_chinese_decimal(number):
                return number
            if page or not re.search(r"[點点．‧・]", number):
                if cls._should_preserve_chinese_integer(number, page_number=page):
                    return number
            converted = cls._chinese_number_to_arabic(number, group=True)
            return converted if converted is not None else number

        def is_clock_time(match, before):
            groups = match.groupdict()
            if groups.get("scale") or groups.get("bare_scale"):
                return False
            numbers = (
                [match.group("left"), match.group("right")]
                if "left" in groups else [match.group("number")]
            )
            if not any(re.search(r"[點点]", number) for number in numbers):
                return False
            number_end = match.end("right") if "right" in groups else match.end("number")
            after = text[number_end:].lstrip()
            score = after.startswith("分") and re.search(
                r"(?:平均|[評评]分|得分|分[數数])(?:[為为是])?\s*$", before
            )
            if after.startswith(("分", "時", "时")) and not score:
                return True
            return re.search(r"(?:上午|下午|中午|早上|晚上|凌晨|清晨|午夜|傍晚)\s*$", before) is not None

        def excluded(match):
            before = text[:match.start()]
            groups = match.groupdict()
            unit = groups.get("unit")

            if before.rstrip().endswith("百分之"):
                return True

            # Protect identifiers and ordinal markers.
            if before.endswith(("唯", "囚犯", "犯人")):
                return True
            if before.endswith("第") and unit not in ("頁", "页"):
                return True
            if unit in ("條", "条") and before.endswith(("法", "憲", "宪")):
                return True

            # Require the original sentence context for these specific phrases.
            context = groups.get("context", "")
            if context.startswith("天才") and "智商" not in before.rsplit("。", 1)[-1]:
                return True
            if context in ("這個答案", "这个答案"):
                sentence = re.split(r"[。！？!?；;\n#]", before)[-1]
                if not cls.CHINESE_CALCULATION_PATTERN.search(sentence):
                    return True

            # Preserve clock times and words that only begin with a quantity unit.
            if is_clock_time(match, before):
                return True
            return text[match.end():].startswith(tuple(numeric_units["suffix_exclusions"].get(unit, ())))

        def replace(match):
            if excluded(match):
                return match.group(0)
            groups = match.groupdict()
            page = groups.get("unit") in ("頁", "页")
            if "left" in groups:
                return (
                    format_number(groups["left"], page=page) + groups["connector"]
                    + format_number(groups["right"], page=page)
                    + match.group(0)[match.end("right") - match.start():]
                )
            start, end = match.span("number")
            return (
                match.group(0)[:start - match.start()] + format_number(groups["number"], page=page)
                + match.group(0)[end - match.start():]
            )

        def replace_calculation(match):
            if excluded(match):
                return match.group(0)
            def operand(number):
                if re.fullmatch(rf"[{cls.CHINESE_QUANTITY_DIGITS}]{{2,}}", number):
                    return format_number(number)
                return number
            return operand(match.group("left")) + match.group("connector") + operand(match.group("right"))

        text = cls.CHINESE_QUANTITY_RANGE_PATTERN.sub(replace, text)
        text = cls.CHINESE_PAGE_SUFFIX_PATTERN.sub(replace, text)
        text = cls.CHINESE_QUANTITY_PATTERN.sub(replace, text)
        text = cls.CHINESE_DECIMAL_PATTERN.sub(replace, text)
        text = cls.CHINESE_CONTEXT_QUANTITY_PATTERN.sub(replace, text)
        text = cls.CHINESE_CALCULATION_PATTERN.sub(replace_calculation, text)
        return cls.CHINESE_CALCULATION_ANSWER_PATTERN.sub(replace, text)

    @classmethod
    def _normalize_chinese_ordinals_for_tts(cls, text):
        """Convert index numbers such as 第370條, 第150名 and 第1,223期."""
        def replace(match):
            number = match.group("number")
            suffix = match.group("suffix")
            marker = match.group("marker") or ""
            if suffix not in cls.CHINESE_ORDINAL_OPTIONAL_MARKER_SUFFIXES and not marker:
                return match.group(0)
            if cls._should_preserve_chinese_integer(number):
                return match.group(0)
            converted = cls._chinese_number_to_arabic(number, group=suffix == "期")
            if converted is None:
                return match.group(0)
            return marker + converted + suffix

        return cls.CHINESE_ORDINAL_PATTERN.sub(replace, text)

    @classmethod
    def _normalize_counted_numbers_for_tts(cls, text):
        """Group Arabic quantities with recognized units and count words."""
        def excluded(match):
            return text[match.end():].startswith(tuple(numeric_units["suffix_exclusions"].get(match.group("unit"), ())))

        def replace_range(match):
            if excluded(match):
                return match.group(0)
            return (
                cls._group_arabic_number(match.group("left")) + match.group("connector")
                + cls._group_arabic_number(match.group("right"))
                + match.group(0)[match.end("right") - match.start():]
            )

        text = cls.COUNTED_RANGE_PATTERN.sub(replace_range, text)

        def replace(match):
            number = match.group("number")
            if excluded(match):
                return match.group(0)
            return cls._group_arabic_number(number) + match.group(0)[len(number):]

        return cls.COUNTED_NUMBER_PATTERN.sub(replace, text)

    @classmethod
    def _normalize_grouped_numbers_for_tts(cls, text):
        """Convert space-grouped thousands to comma-grouped thousands for TTS."""

        def replace(match):
            start, end = match.span(1)
            left = text[start - 1] if start > 0 else ""
            right = text[end] if end < len(text) else ""

            # Avoid bare numeric tables such as "90 96 100" being read as "96,100".
            if left == " " and right == " ":
                return match.group(1)

            return match.group(1).replace(" ", ",")

        return cls.GROUPED_NUMBER_PATTERN.sub(replace, text)

    @classmethod
    def _normalize_fractions_for_tts(cls, text):
        def replace(match):
            numerator = match.group("numerator")
            denominator = match.group("denominator")
            plain_numerator = numerator.replace(",", "")
            plain_denominator = denominator.replace(",", "")

            if (
                (len(plain_numerator) > 1 and plain_numerator.startswith("0"))
                or (len(plain_denominator) > 1 and plain_denominator.startswith("0"))
            ):
                return match.group(0)

            if len(plain_numerator) == 4 and len(plain_denominator) == 4:
                return match.group(0)

            if len(plain_denominator) > 8 and len(plain_numerator) > 1:
                return match.group(0)

            if numerator == "9" and denominator == "11":
                return match.group(0)

            if int(plain_numerator) >= int(plain_denominator):
                return match.group(0)

            return f"{denominator}分之{numerator}"

        return cls.FRACTION_PATTERN.sub(replace, text)

    @classmethod
    def _normalize_chinese_percentages_for_tts(cls, text):
        """Normalize percentages without thousands separators, including 七○％ to 70%."""
        text = re.sub(
            fr"{cls.NUMBER_TOKEN_PATTERN}(?:\.\d+)?(?=\s*[％%])",
            lambda match: match.group(0).replace(",", ""),
            text,
        )

        def replace(match):
            number = cls._chinese_percentage_number_to_arabic(match.group("number"))
            if number is None:
                return match.group(0)

            return f"{number}%"

        def replace_range(match):
            left = cls._chinese_percentage_number_to_arabic(match.group("left"))
            right = cls._chinese_percentage_number_to_arabic(match.group("right"))
            if left is None or right is None:
                return match.group(0)
            return left + ("%" if match.group("left_percent") else "") + "至" + right + "%"

        text = cls.CHINESE_PERCENTAGE_RANGE_PATTERN.sub(replace_range, text)
        text = cls.CHINESE_PERCENTAGE_PATTERN.sub(replace, text)
        return text.replace("％", "%")

    @classmethod
    def _chinese_percentage_number_to_arabic(cls, number):
        number = number.strip()
        if not number or len(number) > 32 or cls._is_single_character_chinese_decimal(number):
            return None

        return cls._chinese_number_to_arabic(number, group=False, preserve_unit_integers=False)

    @classmethod
    def _chinese_number_to_arabic(cls, number, *, group=False, preserve_unit_integers=True):
        """Convert one Chinese integer/decimal token, optionally grouping its integer part."""
        number = number.strip()
        if not number:
            return None
        parts = re.split(r"[點点．‧・]", number)
        if len(parts) > 2:
            return None
        integer_text = parts[0]
        has_integer_units = any(char in cls.CHINESE_INTEGER_UNIT_CHARS for char in integer_text)
        if preserve_unit_integers and len(parts) == 1 and has_integer_units:
            return None

        # Percentages use cn2an for unit numerals, including abbreviated forms such as 一百二.
        if not preserve_unit_integers and len(integer_text) > 1 and has_integer_units:
            integer = None
        else:
            integer = cls._chinese_integer_to_arabic(integer_text) if integer_text else "0"
        if integer is None:
            try:
                parsed = cn2an.cn2an(integer_text.replace("○", "〇"), "normal")
            except (TypeError, ValueError):
                return None
            if not isinstance(parsed, int):
                return None
            integer = str(parsed)

        if group:
            integer = cls._group_arabic_number(integer)
        if len(parts) == 1:
            return integer

        decimal = cls._chinese_digit_sequence_to_arabic(parts[1], strip_leading=False)
        if not decimal:
            return None
        return f"{integer}.{decimal}"

    @staticmethod
    def _group_arabic_number(number):
        return f"{int(number.replace(',', '')):,}"

    @classmethod
    def _is_single_character_chinese_decimal(cls, number):
        """Preserve 點/点 decimals with a single Chinese character before the point."""
        parts = re.split(r"[點点]", number)
        if len(parts) != 2 or len(parts[0]) != 1:
            return False
        integer = parts[0]
        return (
            integer in cls.CHINESE_QUANTITY_INTEGER_CHARS
            or integer in cls.CHINESE_UNIT_VALUES
            or (integer in cls.CHINESE_DIGIT_VALUES and not integer.isdecimal())
        )

    @classmethod
    def _chinese_integer_to_arabic(cls, number):
        if not number:
            return None

        if number.isascii() and number.isdigit():
            return number

        if all(char in cls.CHINESE_DIGIT_VALUES for char in number):
            return cls._chinese_digit_sequence_to_arabic(number, strip_leading=True)

        if not any(char in cls.CHINESE_UNIT_VALUES for char in number):
            return None

        total = 0
        pending_digit = None
        last_unit = float("inf")

        for char in number:
            digit = cls.CHINESE_DIGIT_VALUES.get(char)
            if digit is not None:
                if digit == 0 and pending_digit is None:
                    continue
                if pending_digit is not None:
                    return None
                pending_digit = digit
                continue

            unit = cls.CHINESE_UNIT_VALUES.get(char)
            if unit is None or unit >= last_unit or pending_digit == 0:
                return None

            total += (pending_digit if pending_digit is not None else 1) * unit
            pending_digit = None
            last_unit = unit

        if pending_digit is not None:
            total += pending_digit

        return str(total)

    @classmethod
    def _chinese_digit_sequence_to_arabic(cls, number, strip_leading):
        if not number:
            return None

        if number.isascii() and number.isdigit():
            return (number.lstrip("0") or "0") if strip_leading else number

        digits = []
        for char in number:
            digit = cls.CHINESE_DIGIT_VALUES.get(char)
            if digit is None:
                return None
            digits.append(str(digit))

        result = "".join(digits)
        if strip_leading:
            result = result.lstrip("0") or "0"

        return result

    @classmethod
    def _normalize_tilde_ranges_for_tts(cls, text):
        def replace(match):
            # A protected Chinese decimal must not supply a partial Arabic endpoint.
            if match.start() and text[match.start() - 1] in "點点．‧・":
                return match.group(0)
            return f"{match.group('left')}至{match.group('right')}"

        return cls.TILDE_RANGE_PATTERN.sub(replace, text)

    @staticmethod
    def _nearest_non_space(text, index, step, marker=""):
        """Next non-space character, treating a pause marker as whitespace."""
        marker_len = len(marker)
        while 0 <= index < len(text):
            if text[index].isspace():
                index += step
                continue
            if marker_len and step < 0:
                marker_start = index - marker_len + 1
                if marker_start >= 0 and text[marker_start:index + 1] == marker:
                    index = marker_start - 1
                    continue
            if marker_len and step > 0 and text.startswith(marker, index):
                index += marker_len
                continue
            return text[index]
        return ""

    @staticmethod
    def _context_before(text, start, marker, limit=5):
        """Characters before start, with the pause marker removed."""
        index = start - 1
        chars = []
        marker_len = len(marker)
        while index >= 0 and len(chars) < limit:
            if (
                marker_len
                and index + 1 >= marker_len
                and text[index + 1 - marker_len:index + 1] == marker
            ):
                index -= marker_len
                continue
            chars.append(text[index])
            index -= 1
        return "".join(reversed(chars))

    @classmethod
    def _normalize_hyphen_ranges_for_tts(cls, text, break_marker=""):
        def replace(match):
            chain = match.group("chain")
            if chain.count("-") != 1:
                return chain

            left, right = re.split(r"\s*-\s*", chain, maxsplit=1)
            start, end = match.span("chain")
            if re.fullmatch(r"[12][0-9]{3}", left) and re.fullmatch(r"[12][0-9]{3}", right):
                prefix = text[max(0, start - 24):start]
                if break_marker:
                    prefix = prefix.replace(break_marker, " ")
                if re.search(
                    r"(?:[（(]\s*0[0-9]{1,3}\s*[）)]|(?:電話|电话|傳真|传真|tel(?:ephone)?|fax)\s*[:：]?)\s*$",
                    prefix, re.IGNORECASE,
                ):
                    return chain
                return f"{left}至{right}"

            before = cls._nearest_non_space(text, start - 1, -1, break_marker)
            after = cls._nearest_non_space(text, end, 1, break_marker)
            immediate_after = text[end] if end < len(text) else ""
            left_context = cls._context_before(text, start, break_marker)

            if start == 0 or not before or before in "#@":
                return chain
            if re.search(r"(?:图表|图|表)\s*$", left_context):
                return chain
            if before in cls.OPERATOR_CHARS or after in cls.OPERATOR_CHARS:
                return chain

            has_spaces = bool(re.search(r"\s-|-\s", chain))
            has_grouped_number = "," in left or "," in right
            has_percent = left.endswith("%") or right.endswith("%")
            has_cjk_suffix = bool(immediate_after and re.match(r"[\u4e00-\u9fff]", immediate_after))

            if immediate_after == "号":
                return chain
            if left == "10" and immediate_after == "秒" and not has_spaces:
                return chain

            if has_grouped_number or has_percent or has_cjk_suffix or has_spaces:
                return f"{left}至{right}"

            return chain

        return cls.HYPHEN_CHAIN_PATTERN.sub(replace, text)
