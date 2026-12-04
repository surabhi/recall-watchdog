"""Government recall source: download and parse into schemas.Recall objects (code only, no agents).

hc.py: the recalls-rappels.canada.ca JSON index plus each recall's detail page, which covers Health Canada,
CFIA and Transport Canada (vehicles, child seats, tires). Called from pipeline.prepare; all downloads are
bulk, so no agency learns what the household owns.
"""
