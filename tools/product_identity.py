"""Target identity for the identity dry run. Pack delivery remains unconfigured."""
NAME = "UNHARNESS"
TARGET = "example-owner/" + NAME
SLUG = NAME.lower()
PROFILE_KEY = SLUG
# Recognize the retired trial spelling in old slugs, settings and camelCase fields.
TRIAL_PATTERN = r"demoapp[-_]?harness"


def settings():
    return {"directory": "." + SLUG, "environment_prefix": NAME + "_",
            "project": SLUG + ".project.json", "product": SLUG + ".product.json",
            "profile_key": PROFILE_KEY}
