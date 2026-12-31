# Copyright (c) 2026 A.I. Hero, Inc.
# All Rights Reserved.
"""zap-baseline.py hooks for .github/workflows/zap-baseline.yaml.

ZAP cuts its target down to the host before it spiders, and an app's / only
redirects a signed-out visitor to sign in, so the crawl would end there.
"""

import os


def zap_spider(zap, target):
    return zap, os.environ["START_PAGE"]
