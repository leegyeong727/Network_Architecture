"""입력 검증 — CONTRACT.md 4절. 저장 · 경보 · SSE 에 쓰기 전에 거른다.

브로커는 내용을 검사하지 않고 깨진 메시지도 그대로 전달한다 → 거르는 일은 앱의 몫이다.
기기 종류(kind)는 토픽에서 읽은 값을 쓴다 (<prefix>/<room>/<kind>/<device_id>).
"""
import json
import math

# 필드 이름 → 허용 범위 (어느 기기 종류에서 오든 같은 이름이면 같은 범위)
RANGES = {
    "temperature": (-40.0, 85.0),
    "humidity": (0.0, 100.0),
    "co2": (0.0, 10000.0),
    "count": (0.0, 1000.0),
    "capacity": (0.0, 1000.0),
    "power": (0.0, 20000.0),
    "energy": (0.0, math.inf),
}
# 종류별로 반드시 있어야 하는 측정값 (경보 판정에 쓰는 값)
REQUIRED = {
    "env": ("temperature", "humidity"),
    "co2": ("co2",),
    "occupancy": ("count", "capacity"),
    "power": ("power", "energy"),
}
STATES = {"door": ("open", "closed"), "vent": ("on", "off")}
IMU_ACC_MAX = 16.0       # g, 샘플의 앞 3개 (ax, ay, az)
IMU_GYRO_MAX = 2000.0    # deg/s, 샘플의 뒤 3개 (gx, gy, gz)


class Invalid(Exception):
    """잘못된 메시지. reason 은 통계(/api/v1/stats)에 쓰는 짧은 이유."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def is_num(v) -> bool:
    # bool 은 int 의 하위 클래스라 따로 뺀다. NaN · Infinity 도 숫자로 보지 않는다.
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def parse_reading(payload: bytes, kind: str, topic_device: str) -> dict:
    """데이터 메시지 하나를 검사한다. 올바르면 dict 를 돌려주고, 아니면 Invalid 를 던진다."""
    try:
        msg = json.loads(payload)
    except ValueError:                       # JSON 이 아님 (UnicodeDecodeError 도 ValueError)
        raise Invalid("not_json") from None
    if not isinstance(msg, dict):
        raise Invalid("not_json")
    if any(k not in msg for k in ("device_id", "seq", "ts", "data")):
        raise Invalid("missing_field")
    if msg["device_id"] != topic_device:
        raise Invalid("device_mismatch")     # 토픽과 본문의 기기가 다르면 어느 쪽도 믿을 수 없다
    seq, ts, data = msg["seq"], msg["ts"], msg["data"]
    if not (is_num(seq) and float(seq).is_integer() and seq >= 1):
        raise Invalid("bad_seq")
    if not is_num(ts):
        raise Invalid("bad_ts")
    if not isinstance(data, dict) or not data:
        raise Invalid("bad_data")
    reason = check_data(kind, data)
    if reason:
        raise Invalid(reason)
    msg["seq"], msg["ts"] = int(seq), int(ts)
    return msg


def check_data(kind: str, data: dict) -> str | None:
    """data 의 값 검사. 문제가 있으면 이유 문자열, 없으면 None."""
    for k, v in data.items():
        if k in RANGES:
            if not is_num(v):
                return "not_number"          # 예: "N/A"
            lo, hi = RANGES[k]
            if not lo <= v <= hi:
                return "out_of_range"        # 예: co2 99999
    for k in REQUIRED.get(kind, ()):
        if k not in data:
            return "missing_value"
    if kind in STATES and data.get("state") not in STATES[kind]:
        return "bad_state"                   # 예: door "ajar", vent "maybe"
    if kind == "imu":
        return _check_imu(data)
    return None


def _check_imu(data: dict) -> str | None:
    samples = data.get("samples")
    if not isinstance(samples, list) or not samples:
        return "imu_samples"                 # 샘플 0개
    for row in samples:
        if not isinstance(row, list) or len(row) != 6 or not all(is_num(x) for x in row):
            return "imu_samples"
        if any(abs(x) > IMU_ACC_MAX for x in row[:3]) or any(abs(x) > IMU_GYRO_MAX for x in row[3:]):
            return "out_of_range"
    return None
