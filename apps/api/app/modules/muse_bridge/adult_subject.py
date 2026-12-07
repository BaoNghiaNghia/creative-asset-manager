"""Prospective adult-only casting contract; no renderer or age classifier.

Existing signed policy snapshots and saved receipts remain immutable. Visual
age suitability is an explicit QA judgment, not verified chronological age.
"""
from typing import Literal, get_args
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

VERSION = "CAM_ADULT_SUBJECT_18PLUS_V1"
AgeRule = Literal["Every generated person must be an adult, clearly over 18 years old. Never generate images or video of a child, teenager, or child-like person."]
RULE = get_args(AgeRule)[0]
HEADER = "X-CAM-Subject-Age-QA"
AgeQa = Literal["adult_confirmed", "no_generated_person", "minor_appearing", "uncertain"]
HOLD = "subject_age_minor"
UNCERTAIN = "subject_age_uncertain"
HOLD_CODES = (HOLD, UNCERTAIN)

class Activate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    expectedRevision: int = Field(ge=1)

def enabled(snapshot):
    return isinstance(snapshot, dict) and (snapshot.get("settings") or {}).get("subjectAgeRule") == RULE

def contract(snapshot):
    if not enabled(snapshot):
        return None
    return {"protocol":VERSION,"minimumSubjectAgeYears":18,"rule":RULE,
            "scope":"generated_people_including_background_and_reference",
            "minorAppearingOrUncertain":"hold","holdReasons":list(HOLD_CODES),
            "uploadQaHeader":HEADER,"acceptedQa":["adult_confirmed","no_generated_person"],
            "qaAuthority":"worker_reported_visual_suitability_not_verified_age",
            "independentVisualAgeVerified":False,
            "instructions":"Use clearly adult people only. Inspect the reference and generated result. If any generated person appears underage or age suitability is uncertain, do not upload; report a hard listing HOLD. Product artwork itself is not a generated person."}

def check_upload(snapshot, verdict, *, person_required=False):
    """Call only for new media after existing exact receipt replay checks."""
    if verdict == "minor_appearing":
        raise HTTPException(422,HOLD)
    if verdict == "uncertain":
        raise HTTPException(422,UNCERTAIN)
    if not enabled(snapshot):
        return None
    if verdict not in ("adult_confirmed","no_generated_person"):
        raise HTTPException(422,"subject_age_qa_required")
    if person_required and verdict != "adult_confirmed":
        raise HTTPException(422,"adult_subject_required")
    return {"policy":VERSION,"verdict":verdict,"authority":"worker_reported",
            "independentVisualAgeVerified":False}

def image_person_required(snapshot,role):
    return role in (1,3) or (5<=role<=12 and snapshot["settings"].get("colorwayStyle")!="editorial_flatlay")

def append_rule(prompt):
    if not isinstance(prompt,str):
        return prompt
    return prompt if RULE in prompt else prompt.rstrip()+" "+RULE

def apply_story(story,snapshot):
    """Apply LAST, after V4, repair and other template overrides."""
    policy=contract(snapshot)
    if policy is None:
        return story
    story["subjectAgePolicy"]=policy
    for plan in (story.get("aspectPlans") or {}).values():
        if not isinstance(plan,dict):
            continue
        for key in ("prompt","referenceImagePrompt"):
            if isinstance(plan.get(key),str):
                plan[key]=append_rule(plan[key])
        repair=plan.get("repairPromptSpec")
        if isinstance(repair,dict):
            for key in ("template","instructions"):
                if isinstance(repair.get(key),str):
                    repair[key]=append_rule(repair[key])
            repair["neverRepair"]=list(dict.fromkeys([*(repair.get("neverRepair") or []),*HOLD_CODES]))
        profile=plan.get("castingProfile")
        if not isinstance(profile,dict):
            profile={"description":"Clearly adult model, appropriate to the intended audience."}
        plan["castingProfile"]={**profile,"description":append_rule(profile.get("description") or "Clearly adult model."),
                                "minimumSubjectAgeYears":18,"subjectAgeRule":RULE}
        plan["subjectAgePolicy"]=policy
    if isinstance(story.get("narrativePrompt"),str):
        story["narrativePrompt"]=append_rule(story["narrativePrompt"])
    return story
