"""Shared timezone and Unix timestamp conversion for the dialog and SQL."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_EVEN
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def timezone_for_name(timezone_name: str):
    name = (timezone_name or "local").strip() or "local"
    if name.casefold() == "local":
        return None
    if name.casefold() in {"utc", "etc/utc", "gmt"}:
        return timezone.utc
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError(f"无法识别时区：{name}") from exc


def _rounded_units(microseconds: int, divisor: int) -> int:
    units, remainder = divmod(microseconds, divisor)
    return units + (remainder * 2 > divisor or (remainder * 2 == divisor and units % 2 != 0))


def local_time_to_timestamp(value: str, timezone_name: str = "local") -> tuple[int, int]:
    raw = (value or "").strip()
    if not raw:
        raise ValueError("请输入日期时间")
    if raw.endswith(("Z", "z")):
        raw = raw[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError as exc:
        raise ValueError("时间格式不正确，请使用 YYYY-MM-DD HH:MM:SS 或 ISO 8601") from exc
    try:
        if parsed.tzinfo is None:
            zone = timezone_for_name(timezone_name)
            naive = parsed
            if zone is None:
                stamp = parsed.timestamp()
                round_trip = datetime.fromtimestamp(stamp)
                alternative = parsed.replace(fold=1).timestamp()
                parsed = parsed.astimezone()
            else:
                parsed = parsed.replace(tzinfo=zone)
                stamp = parsed.utcoffset()
                round_trip = parsed.astimezone(timezone.utc).astimezone(zone).replace(tzinfo=None)
                alternative = parsed.replace(fold=1).utcoffset()
            if round_trip != naive:
                raise ValueError(f"时间在时区 {timezone_name} 中不存在，请检查夏令时切换时间")
            if alternative != stamp:
                raise ValueError("该时间因夏令时回拨而重复，请输入带明确偏移的时间，例如 -04:00 或 -05:00")
        elapsed = parsed.astimezone(timezone.utc) - _EPOCH
        microseconds = (
            (elapsed.days * 86400 + elapsed.seconds) * 1_000_000 + elapsed.microseconds
        )
    except (OverflowError, OSError) as exc:
        raise ValueError("日期时间超出可转换范围") from exc
    return _rounded_units(microseconds, 1_000_000), _rounded_units(microseconds, 1000)


def timestamp_to_local_time(
    value: str, timezone_name: str = "local", precision: str = "auto",
) -> str:
    raw = (value or "").strip()
    if not raw:
        raise ValueError("请输入 Unix 时间戳")
    try:
        stamp = Decimal(raw)
    except InvalidOperation as exc:
        raise ValueError("时间戳必须是数字") from exc
    if not stamp.is_finite():
        raise ValueError("时间戳必须是有限数字")
    if stamp.copy_abs() > 300_000_000_000_000:
        raise ValueError("时间戳超出可转换范围")
    if precision not in {"auto", "seconds", "milliseconds"}:
        raise ValueError("无效的时间戳精度")
    if precision == "milliseconds" or (precision == "auto" and abs(stamp) >= 100_000_000_000):
        stamp /= 1000
    zone = timezone_for_name(timezone_name)
    try:
        if abs(stamp) > 300_000_000_000:
            raise OverflowError()
        microseconds = int((stamp * 1_000_000).to_integral_value(rounding=ROUND_HALF_EVEN))
        converted = (_EPOCH + timedelta(microseconds=microseconds)).astimezone(zone)
    except (OverflowError, OSError, ValueError, InvalidOperation) as exc:
        raise ValueError("时间戳超出可转换范围") from exc
    timespec = "milliseconds" if converted.microsecond else "seconds"
    return converted.isoformat(sep=" ", timespec=timespec)
