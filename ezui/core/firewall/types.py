"""Shared firewall ownership values."""

from enum import StrEnum


class EzuiType(StrEnum):
    RULE = "rule"
    PARENTAL = "parental"
    SERVICE = "service"
    FORWARD = "forward"
    DISCOVERY = "discovery"
