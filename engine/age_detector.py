"""Resource Age Detector. Age is context only; it never classifies a namespace as unused."""
from __future__ import annotations

from datetime import datetime

from models.finding import AgeAssessment
from models.namespace import Namespace
from utils.time_utils import age_in_days


def assess_age(ns: Namespace, minimum_age_days: int, now: datetime | None = None) -> AgeAssessment:
    age = age_in_days(ns.created_at, now)
    if age is None:
        return AgeAssessment(None, False, "Namespace creation time is not available")
    if age >= minimum_age_days:
        return AgeAssessment(age, True,
                             f"Namespace is {age} days old (threshold {minimum_age_days} days)")
    return AgeAssessment(age, False,
                         f"Namespace is only {age} days old (threshold {minimum_age_days} days)")
