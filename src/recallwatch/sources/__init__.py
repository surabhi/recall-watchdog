"""Government recall sources: download and parse into schemas.Recall objects (code only, no agents).

hc.py: Health Canada / CFIA JSON index plus each recall's detail page (consumer, food, health, and the
child-seat and tire records Transport Canada publishes there). tc.py: Transport Canada vehicle CSVs.
Both are called from pipeline.prepare; all downloads are bulk, so no agency learns what the household owns.
"""
