"""Extract explicit personal facts. Store only user-declared facts, never model guesses."""
import re

ORDER_ID_PATTERNS = (
    r'\b(ORD[- ]?[A-Z0-9]{3,16})\b',
    r'(?:^|\s)#(\d{3,12})\b',
    r'\border\s+(?:id|no|number|#|:)?\s*([A-Z0-9-]{4,20})\b',
)

PATTERNS = [
    ('name', r'\bmy name is\s+([a-z][a-z -]{0,35}?)(?=\s+and\b|[.,!?]|$)'),
    ('favorite_programming_language', r'\bmy favou?rite programming language is\s+([a-z+#.0-9-]+)'),
    ('favorite_programming_language',
     r'\b(?:i prefer|i now prefer|i prefer using)\s+(python|java|javascript|typescript|go|rust|c\+\+|c#)\b'),
    ('email', r'\b([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})\b'),
    ('notification_preference', r'\bi prefer\s+(email|sms|text|phone)\s+notifications?'),
]

_STOP_ORDER_WORDS = {'STATUS', 'NUMBER', 'REFUND', 'CANCEL', 'HISTORY', 'DETAILS', 'WHERE', 'CHECK', 'AGAIN', 'PLEASE', 'ABOUT'}


def extract_order_id(text: str) -> str:
    """Extract real-world order IDs: ORD-1002, #1042, order 1042, etc."""
    if not text:
        return ''
    for pattern in ORDER_ID_PATTERNS:
        m = re.search(pattern, text, re.I)
        if m:
            raw = m.group(1).strip().rstrip('.,!?').upper().replace(' ', '-')
            if raw in _STOP_ORDER_WORDS or not any(ch.isdigit() for ch in raw):
                continue
            return raw
    return ''


def extract_facts(text):
    found = {}
    for key, pattern in PATTERNS:
        m = re.search(pattern, text, re.I)
        if m:
            value = m.group(1).strip().rstrip('.,!?')
            if key == 'email':
                value = value.lower()
            found[key] = value
    oid = extract_order_id(text)
    if oid:
        found['order_id'] = oid
    return found


def memory_question(q):
    low = q.lower()
    return any(x in low for x in (
        'what is my name', "what's my name", 'what was my name',
        'what is my favorite', 'what is my favourite', 'what programming language',
        'what language do i prefer', 'what did i tell you', 'what was my order number',
        'what is my order number', 'remember about me', 'remember my',
        'summarize our conversation', 'summarise our conversation',
        'what did we discuss', 'what do you know about me',
    ))