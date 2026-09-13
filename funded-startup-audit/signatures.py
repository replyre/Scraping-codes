"""
Tech-stack signatures — the dictionary behind Rahul's four questions.

Hand-written rather than vendoring Wappalyzer's database, so there is no licence
question and every pattern is one we can explain to a prospect on a call.

Each entry is (product name, regex). Patterns are matched against a single
haystack per company built from:
  - every network request URL the page made (this is what catches tags injected
    at runtime by GTM, which a plain HTML fetch never sees)
  - all inline <script> text
  - the raw HTML
  - cookie names

Buckets map to the report columns:
  ADS       -> media buying: which ad platforms are they set up on
  ANALYTICS -> which analytics service
  CRO       -> A/B testing, session replay, popups, conversational conversion
  SEO_TOOLS -> SEO tooling / verification signals

Session-replay + heatmap tools deliberately appear in BOTH ANALYTICS and CRO:
installing Hotjar or Clarity is an analytics choice AND evidence of CRO intent.
"""

from __future__ import annotations

import re

ADS: list[tuple[str, str]] = [
    ("Meta Pixel",            r"connect\.facebook\.net|fbevents\.js|facebook\.com/tr\?|\bfbq\s*\(|_fbp"),
    ("Meta CAPI",             r"graph\.facebook\.com/v\d+\.\d+/\w+/events"),
    ("Google Ads",            r"gtag/js\?id=AW-|googleadservices\.com|conversion_async|googleads\.g\.doubleclick\.net|\bAW-\d{9,}"),
    ("Google Floodlight/DV360", r"fls\.doubleclick\.net|ad\.doubleclick\.net|\bDC-\d+"),
    ("Google Remarketing",    r"googletagservices\.com|pagead2\.googlesyndication\.com"),
    ("Microsoft/Bing Ads",    r"bat\.bing\.com|uetq|clarity\.ms/tag/.*uet"),
    ("LinkedIn Ads",          r"snap\.licdn\.com|_linkedin_partner_id|linkedin\.com/px"),
    ("TikTok Ads",            r"analytics\.tiktok\.com|ttq\.load|tiktok.*pixel"),
    ("X (Twitter) Ads",       r"static\.ads-twitter\.com|analytics\.twitter\.com|\btwq\s*\("),
    ("Snapchat Ads",          r"sc-static\.net/scevent|tr\.snapchat\.com|snaptr\s*\("),
    ("Pinterest Ads",         r"s\.pinimg\.com/ct|ct\.pinterest\.com|\bpintrk\s*\("),
    ("Reddit Ads",            r"redditstatic\.com/ads|alb\.reddit\.com|\brdt\s*\("),
    ("Quora Ads",             r"q\.quora\.com/_/ad|qevents\.js"),
    ("Taboola",               r"taboola\.com|trc\.taboola"),
    ("Outbrain",              r"outbrain\.com|amplify\.outbrain"),
    ("Criteo",                r"criteo\.(com|net)|static\.criteo"),
    ("Amazon Ads",            r"amazon-adsystem\.com|s\.amazon-adsystem"),
    ("InMobi",                r"inmobi\.com/.*(?:pixel|track)"),
    ("Moloco",                r"moloco\.com|molocoads"),
    ("Affle/mediasmart",      r"affle\.com|mediasmart\.io"),
    ("AdRoll",                r"adroll\.com|d\.adroll"),
    ("Shareasale/Impact",     r"shareasale\.com|impactradius|impact\.com/campaign"),
]

ANALYTICS: list[tuple[str, str]] = [
    ("Google Analytics 4",    r"gtag/js\?id=G-|\bG-[A-Z0-9]{8,}\b|google-analytics\.com/g/collect"),
    ("Universal Analytics",   r"\bUA-\d{4,}-\d+\b|google-analytics\.com/analytics\.js"),
    ("Google Tag Manager",    r"googletagmanager\.com/gtm\.js|\bGTM-[A-Z0-9]{5,}\b"),
    ("Mixpanel",              r"mixpanel\.com|cdn\.mxpnl\.com"),
    ("Amplitude",             r"amplitude\.com|cdn\.amplitude"),
    ("Segment",               r"segment\.(com|io)|cdn\.segment"),
    ("Heap",                  r"heap(?:analytics)?\.com|cdn\.heapanalytics"),
    ("PostHog",               r"posthog\.com|/static/array\.js.*posthog|i\.posthog"),
    ("Microsoft Clarity",     r"clarity\.ms|clarity\.js"),
    ("Hotjar",                r"static\.hotjar\.com|hotjar\.io|\bhj\s*\("),
    ("Plausible",             r"plausible\.io"),
    ("Fathom",                r"cdn\.usefathom\.com"),
    ("Matomo",                r"matomo\.(js|php)|piwik\.(js|php)"),
    ("Umami",                 r"umami\.is|/umami\.js"),
    ("Adobe Analytics",       r"omtrdc\.net|adobedtm\.com|s_code\.js|demdex\.net"),
    ("FullStory",             r"fullstory\.com|fs\.identify"),
    ("Smartlook",             r"smartlook\.com|rec\.smartlook"),
    ("Contentsquare",         r"contentsquare\.net|content-square"),
    ("Yandex Metrica",        r"mc\.yandex\.ru|metrika"),
    ("CleverTap",             r"clevertap\.com|wzrkt\.com"),
    ("MoEngage",              r"moengage\.com|cdn\.moengage"),
    ("WebEngage",            r"webengage\.com|ssl\.widgets\.webengage"),
    ("Netcore",               r"netcoresmartech\.com|smartech\.js"),
    ("Zoho PageSense",        r"pagesense\.io|cdn\.pagesense"),
    ("Kissmetrics",           r"kissmetrics\.(com|io)"),
    ("Quantcast",             r"quantserve\.com|quantcast"),
    ("Snowplow",              r"snowplowanalytics|sp\.js.*snowplow"),
]

CRO: list[tuple[str, str]] = [
    # A/B testing & personalisation — the strongest "they do CRO" evidence.
    ("VWO",                   r"visualwebsiteoptimizer\.com|dev\.visualwebsiteoptimizer|_vwo"),
    ("Optimizely",            r"optimizely\.com|cdn\.optimizely"),
    ("AB Tasty",              r"abtasty\.com|try\.abtasty"),
    ("Convert.com",           r"cdn-\d+\.convertexperiments\.com|convertexperiments"),
    ("Kameleoon",             r"kameleoon\.(com|io)"),
    ("Dynamic Yield",         r"dynamicyield\.com|cdn\.dynamicyield"),
    ("Mutiny",                r"mutinycdn\.com|mutinyhq"),
    # Sunset in 2023, so a hit is usually legacy code. A bare `optimize.js` match
    # is far too loose (plenty of unrelated bundles use that filename) and was
    # producing false "they do A/B testing" verdicts on Mamaearth/boAt.
    ("Google Optimize",       r"googleoptimize\.com|google_optimize|\bOPT-[A-Z0-9]{6,}"),
    ("Statsig",               r"statsig\.com|featuregates"),
    ("GrowthBook",            r"growthbook\.io"),
    # Session replay / heatmaps — also counted under analytics.
    ("Hotjar",                r"static\.hotjar\.com|hotjar\.io|\bhj\s*\("),
    ("Microsoft Clarity",     r"clarity\.ms|clarity\.js"),
    ("Smartlook",             r"smartlook\.com"),
    ("FullStory",             r"fullstory\.com"),
    ("Lucky Orange",          r"luckyorange\.com"),
    ("Mouseflow",             r"mouseflow\.com"),
    ("Contentsquare",         r"contentsquare\.net"),
    ("Zoho PageSense",        r"pagesense\.io"),
    # Popups / lead capture / on-site conversion
    ("OptinMonster",          r"optinmonster\.(com|app)"),
    ("Privy",                 r"privy\.com|privymktg"),
    ("Klaviyo",               r"klaviyo\.com|static\.klaviyo"),
    ("Wisepops",              r"wisepops\.com"),
    ("Sleeknote",             r"sleeknote\.com"),
    ("Mailmodo",              r"mailmodo\.com"),
    ("Wigzo",                 r"wigzo\.com"),
    # Landing-page builders — running dedicated LPs is a CRO practice
    ("Unbounce",              r"unbounce\.com|ubembed"),
    ("Instapage",             r"instapage\.com|pageserve"),
    ("Leadpages",             r"leadpages\.(net|co)"),
    ("Webflow LP",            r"webflow\.com/js|webflow\.js"),
    # Conversational conversion
    ("Intercom",              r"intercom\.io|widget\.intercom|intercomcdn"),
    ("Drift",                 r"js\.driftt\.com|drift\.com"),
    ("Tidio",                 r"tidio(?:chat)?\.(com|co)"),
    ("Crisp",                 r"crisp\.chat"),
    ("Zoho SalesIQ",          r"salesiq\.zoho"),
    ("Freshchat",             r"freshchat\.com|wchat\.freshchat"),
    ("WhatsApp widget",       r"wa\.me/|api\.whatsapp\.com/send|wati\.io|aisensy"),
    ("Calendly",              r"calendly\.com"),
    ("Chili Piper",           r"chilipiper\.com"),
    ("HubSpot forms",         r"js\.hs-scripts\.com|hsforms\.net|hs-analytics"),
]

SEO_TOOLS: list[tuple[str, str]] = [
    ("Search Console verified", r'name=["\']google-site-verification'),
    ("Bing Webmaster verified", r'name=["\']msvalidate\.01'),
    ("Yandex Webmaster",        r'name=["\']yandex-verification'),
    ("Ahrefs verified",         r'name=["\']ahrefs-site-verification'),
    ("Semrush verified",        r'name=["\']semrush'),
    ("Yoast SEO",               r"yoast|wpseo"),
    ("RankMath",                r"rank-?math"),
    ("All in One SEO",          r"aioseo|all in one seo"),
    ("next-seo",                r"next-seo|nextjs-seo"),
    ("Schema plugin",           r"schema-graph|schema\.org.*@graph"),
]

BUCKETS = {"ads": ADS, "analytics": ANALYTICS, "cro": CRO, "seo_tools": SEO_TOOLS}

# Pre-compile once — these run against a large haystack per company.
_COMPILED = {
    bucket: [(name, re.compile(pat, re.I)) for name, pat in entries]
    for bucket, entries in BUCKETS.items()
}


def detect(haystack: str) -> dict[str, list[str]]:
    """Match every bucket against one company's combined evidence blob."""
    found: dict[str, list[str]] = {}
    for bucket, pats in _COMPILED.items():
        hits: list[str] = []
        for name, rx in pats:
            if name not in hits and rx.search(haystack):
                hits.append(name)
        found[bucket] = hits
    return found


# Analytics products that indicate real product/behavioural analytics rather than
# just "we pasted the GA snippet in". Used by the scorer: a company with only GA4
# has an analytics GAP even though the analytics column is non-empty.
DEEP_ANALYTICS = {
    "Mixpanel", "Amplitude", "Segment", "Heap", "PostHog", "Adobe Analytics",
    "FullStory", "Contentsquare", "CleverTap", "MoEngage", "WebEngage",
    "Netcore", "Snowplow", "Smartlook", "Microsoft Clarity", "Hotjar",
}

# CRO tools that mean actual experimentation, not just a chat widget. A site with
# only WhatsApp + Calendly is "Partial", not "Yes".
REAL_TESTING = {
    "VWO", "Optimizely", "AB Tasty", "Convert.com", "Kameleoon", "Dynamic Yield",
    "Mutiny", "Google Optimize", "Statsig", "GrowthBook", "Zoho PageSense",
}
REPLAY_TOOLS = {
    "Hotjar", "Microsoft Clarity", "Smartlook", "FullStory", "Lucky Orange",
    "Mouseflow", "Contentsquare",
}
