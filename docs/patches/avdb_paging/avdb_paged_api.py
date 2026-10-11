"""Bounded, authenticated automation API alongside the signed AVDB release.

Launch with uvicorn avdb_paged_api:app and put this directory on PYTHONPATH.
No files in the signed release are modified.
"""
import json
from datetime import date, datetime, time

from fastapi import Depends, HTTPException, Query
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.api.application import app
from app.api.deps import api_key_or_jwt
from app.core.database import get_db
from app.models.article import Article


def query_page(db, *, keyword, sections, start_date, page_size, cursor, snapshot):
    """Keyset traversal remains bounded even for an empty keyword."""
    if snapshot is None:
        snapshot = int(db.query(func.max(Article.tid)).scalar() or 0)
    q = db.query(Article).filter(Article.tid <= snapshot)
    if cursor is not None:
        q = q.filter(Article.tid < cursor)
    if keyword:
        # Match literal user text rather than SQL wildcard expressions.
        escaped = keyword.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
        pattern = '%' + escaped + '%'
        q = q.filter(or_(Article.number.ilike(pattern, escape='\\'), Article.title.ilike(pattern, escape='\\')))
    if sections:
        q = q.filter(Article.section.in_(sections))
    resource_date = func.coalesce(Article.publish_date, Article.update_time, Article.create_time)
    if start_date:
        q = q.filter(func.date(resource_date) >= start_date)
    rows = q.order_by(Article.tid.desc()).limit(page_size + 1).all()
    more = len(rows) > page_size
    rows = rows[:page_size]
    items = []
    for row in rows:
        published = row.publish_date or row.update_time or row.create_time
        items.append({
            'tid': row.tid, 'number': row.number or '', 'title': row.title,
            'section': row.section, 'category': row.category or '',
            'website': row.website or '', 'magnet': row.magnet or '',
            'post_time': published.isoformat() if published else '',
            'size_mb': row.size,
        })
    return {'code': 0, 'message': '操作成功', 'data': {
        'items': items, 'snapshot': snapshot,
        'next_cursor': rows[-1].tid if more else None,
    }}


@app.get('/api/v1/automation/torrents')
def automation_torrents(
    keyword: str = Query('', max_length=200),
    sections: str = Query('[]', max_length=4096),
    start_date: str = Query('', max_length=10),
    page_size: int = Query(100, ge=1, le=100),
    cursor: int | None = Query(None, ge=1),
    snapshot: int | None = Query(None, ge=0),
    db: Session = Depends(get_db),
    auth=Depends(api_key_or_jwt),
):
    try:
        selected = json.loads(sections)
        if not isinstance(selected, list) or len(selected) > 30 or any(
            not isinstance(value, str) or not value or len(value) > 255 for value in selected
        ):
            raise ValueError('invalid sections')
        cutoff = date.fromisoformat(start_date) if start_date else None
        if cursor is not None and snapshot is None:
            raise ValueError('cursor requires snapshot')
    except (ValueError, TypeError):
        raise HTTPException(status_code=422, detail='板块、日期或分页参数无效')
    return query_page(db, keyword=keyword.strip(), sections=selected,
                      start_date=cutoff, page_size=page_size, cursor=cursor, snapshot=snapshot)

# The release mounts its frontend at '/'; register ahead of that catch-all.
_paging_route = app.router.routes.pop()
app.router.routes.insert(0, _paging_route)
