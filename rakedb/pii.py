"""Configurable PII masking for MSISDN, IMSI, device ids, and other sensitive fields.

Masking applies to *output* (CLI tables, JSON exports in masked mode, web views,
logs). Source data is never modified. Masking is off by default and controlled by
``PiiConfig``.
"""

from __future__ import annotations

import re
from typing import Any

from .config import PiiConfig

# Built-in sensitive field names (lowercased, substring match on key).
_MSISDN_KEYS = {"e164", "msisdn", "msisdnnumber", "phonenumber", "phone", "number", "telephonenumber"}
_IMSI_KEYS = {"imsi", "imsinumber", "imsiid"}
_DEVICE_KEYS = {"imei", "iccid", "meid", "deviceid", "device_id", "esn", "serialnumber", "serial_number"}
_OTHER_KEYS = {"firstname", "lastname", "name", "email", "address", "accountid", "account", "customerid"}


def mask_value(value: Any, *, keep_last: int, mask_char: str = "*") -> Any:
    if value is None:
        return None
    s = str(value)
    digits = re.sub(r"\s+", "", s)
    # preserve non-digit structure lightly; mask all but last `keep_last` chars
    if len(digits) <= keep_last:
        return value
    prefix_len = max(0, len(digits) - keep_last)
    return mask_char * prefix_len + digits[-keep_last:] if keep_last > 0 else mask_char * len(digits)


def _key_category(key: str, extra: list[str]) -> str | None:
    kl = key.lower().replace("-", "_")
    kl_flat = kl.replace("_", "")
    if kl in _MSISDN_KEYS or kl_flat in _MSISDN_KEYS or "msisdn" in kl or kl_flat == "e164":
        return "msisdn"
    if kl in _IMSI_KEYS or kl_flat in _IMSI_KEYS or "imsi" in kl:
        return "imsi"
    if kl in _DEVICE_KEYS or kl_flat in _DEVICE_KEYS or "imei" in kl or "iccid" in kl:
        return "device"
    if kl in _OTHER_KEYS or kl_flat in _OTHER_KEYS:
        return "other"
    for e in extra:
        if e.lower() in kl or e.lower() == kl:
            return "other"
    return None


class PiiMasker:
    def __init__(self, config: PiiConfig | None = None, *, enabled: bool | None = None):
        self.config = config or PiiConfig()
        self.enabled = self.config.enabled if enabled is None else enabled

    def mask_scalar(self, key: str, value: Any) -> Any:
        if not self.enabled or value is None or isinstance(value, (dict, list)):
            return value
        cat = _key_category(key, self.config.extra_fields)
        if cat is None:
            return value
        keep = {
            "msisdn": self.config.msisdn_keep_last,
            "imsi": self.config.imsi_keep_last,
            "device": self.config.device_keep_last,
            "other": 0,
        }[cat]
        return mask_value(value, keep_last=keep, mask_char=self.config.mask_char)

    def mask_obj(self, obj: Any, key: str = "") -> Any:
        if not self.enabled:
            return obj
        if isinstance(obj, dict):
            return {k: self.mask_obj(v, k) for k, v in obj.items()}
        if isinstance(obj, list):
            return [self.mask_obj(v, key) for v in obj]
        return self.mask_scalar(key, obj)

    def mask_row(self, columns: list[str], row: list[Any]) -> list[Any]:
        if not self.enabled:
            return row
        out = []
        for col, val in zip(columns, row, strict=False):
            out.append(self._mask_deep(col, val))
        return out

    def _mask_deep(self, key: str, val: Any) -> Any:
        if isinstance(val, dict):
            return {k: self._mask_deep(k, v) for k, v in val.items()}
        if isinstance(val, list):
            return [self._mask_deep(key, v) for v in val]
        return self.mask_scalar(key, val)

    def mask_table(self, columns: list[str], rows: list[list[Any]]) -> tuple[list[str], list[list[Any]]]:
        return columns, [self.mask_row(columns, r) for r in rows]

    def mask_text(self, text: str) -> str:
        """Best-effort masking of MSISDN/IMSI-looking numbers in free text (for logs)."""
        if not self.enabled:
            return text
        return re.sub(r"\b\d{10,15}\b", lambda m: mask_value(m.group(0), keep_last=3), text)
