"""Neutral procurement identities. Names and evidence never supply missing values."""

import re


TAXONOMY_VERSION = "procurement-v1"
PATTERNS = {
    "similar_work_experience": r"\b(?:similar (?:work|services?|assignments?)|same kind of work|comparable (?:work|services?|projects?))\b",
    "general_business_experience": r"\b(?:general (?:business|bidder) experience|time in business|minimum bidder experience)\b",
    "relevant_trade_experience": r"\b(?:trade experience|experience in (?:(?:the |a )?relevant |the )?trade|years in (?:(?:the |a )?relevant |the )?trade)\b",
    "relevant_experience": r"\brelevant (?:project |professional )?experience\b",
    "private_sector_experience": r"\b(?:private[- ]sector)\b.*\bexperience\b|\bexperience\b.*\bprivate[- ]sector\b",
    "maintenance_experience": r"\b(?:amc|maintenance) experience\b|\bexperience\b[^.;]{0,95}\b(?:amc|maintenance)\b",
    "institutional_experience": r"\b(?:institutional|universit(?:y|ies)|research institutes?)\b.*\bexperience\b|\bexperience\b.*\b(?:institutional|universit(?:y|ies)|research institutes?)\b",
    "government_experience": r"\b(?:government|govt|public sector)\b.*\bexperience\b|\bexperience\b.*\b(?:government|govt|public sector)\b",
    "registered_office_location": r"\b(?:(?:registered|local|proper) office|office (?:in|location|presence))\b",
    "service_center_location": r"\bservice cent(?:re|er)\b",
    "pan_registration": r"\b(?:pan|permanent account number)\b",
    "gst_registration": r"\b(?:gst|gstin|goods and services tax)\b",
    "company_incorporation": r"\b(?:incorporation|registered as a firm|firm or company registration)\b",
    "non_blacklisting": r"\b(?:blacklist\w*|black listing|debar\w*)\b",
    "average_annual_turnover": r"\baverage (?:annual )?turnover\b",
    "maintenance_turnover": r"\b(?:maintenance|amc) turnover\b",
    "annual_turnover": r"\b(?:annual turnover|total turnover|yearly turnover)\b",
    "net_worth": r"\bnet worth\b",
    "project_count": r"\b(?:project count|number of (?:completed |similar )?projects|similar completed projects)\b",
    "project_value": r"\b(?:project|contract|assignment) value\b",
    "employee_count": r"\b(?:employee count|number of employees|total employees|workforce size)\b",
    "certification": r"\b(?:certifications?|iso \d+|cmmi(?: level)? \d+)\b",
}

PATTERNS = {key: re.compile(value, re.I) for key, value in PATTERNS.items()}
DISPLAY = {key: key.replace("_", " ").capitalize() for key in PATTERNS}
DISPLAY.update(pan_registration="PAN registration", gst_registration="GST registration")


def concepts(text):
    text = " ".join(str(text).replace("_", " ").split())
    found = {key for key, pattern in PATTERNS.items() if pattern.search(text)}
    if "average_annual_turnover" in found:
        found.discard("annual_turnover")
    return found


def identity(name, wording=""):
    key = str(name).casefold().replace(" ", "_")
    if key in PATTERNS and key != "general_business_experience":
        return key
    named = concepts(name)
    support = concepts(wording)
    # A generic label may be contextualized by one substantive, grounded concept.
    if named <= {"general_business_experience"}:
        if len(support) == 1:
            return next(iter(support))
        return next(iter(named)) if not support and named else None
    if {"government_experience", "institutional_experience"} <= named:
        # The claim explicitly identifies the government-qualified institutional subset.
        return "government_experience"
    return next(iter(named)) if len(named) == 1 else None
