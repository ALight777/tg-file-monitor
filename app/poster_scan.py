"""Durable, bounded poster discovery with recent additions and periodic audits."""
import hashlib
import json


class PosterScan:
    def __init__(self, guard, identity, libraries, *, scan_limit=500, review_hours=168):
        self.guard = guard
        # 0 is an unlimited library discovery pass. API calls are still paged.
        self.scan_limit = max(0, int(scan_limit or 0))
        self.review_seconds = review_hours * 3600
        key = hashlib.sha256(json.dumps(identity, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        scopes = guard.state.setdefault('poster_scans', {})
        self.state = scopes.setdefault(key, {'libraries': {}, 'next_library': 0})
        self.libraries = libraries or ['']
        index = int(self.state.get('next_library', 0)) % len(self.libraries)
        self.library = self.libraries[index]
        self.index = index
        self.entry = self.state['libraries'].setdefault(self.library, {
            'cursor': 0, 'mode': 'full', 'started_at': guard.clock(),
            'watermark': 0, 'full_completed_at': 0, 'pending': {},
        })
        now = guard.clock()
        if self.entry['mode'] == 'recent' and not self.entry['cursor'] and (
            now - self.entry['full_completed_at'] >= self.review_seconds
        ):
            self.entry.update(mode='full', started_at=now)
        if not self.entry['cursor']:
            self.entry['started_at'] = now
        self.scanned = 0
        self.pages = 0
        self.finished = False
        self.initial_cursor = self.entry['cursor']

    @property
    def since(self):
        # Overlap handles timestamp precision and brief Emby indexing delays.
        return max(0, self.entry['watermark'] - 300) if self.entry['mode'] == 'recent' else None

    def ready_candidates(self):
        now = self.guard.clock()
        return [item for item in self.entry['pending'].values()
                if float(item.get('retry_at', 0)) <= now]

    def save_page(self, result):
        count = max(0, int(result.get('scanned_count') or 0))
        self.scanned += count
        self.pages += 1
        for item in result.get('items') or []:
            if item.get('id'):
                self.entry['pending'].setdefault(str(item['id']), dict(item))
        if result.get('has_more'):
            next_cursor = int(result.get('next_start_index') or 0)
            if next_cursor <= self.entry['cursor']:
                raise ValueError('海报扫描游标未前进，已保留当前位置')
            self.entry['cursor'] = next_cursor
        else:
            if self.entry['mode'] == 'full':
                self.entry['full_completed_at'] = self.guard.clock()
            self.entry['watermark'] = self.entry['started_at']
            self.entry.update(cursor=0, mode='recent')
            self.finished = True
        self.guard.save()

    def acknowledge(self, item_id, success):
        key = str(item_id)
        if success:
            self.entry['pending'].pop(key, None)
        elif key in self.entry['pending']:
            self.entry['pending'][key]['retry_at'] = max(
                self.guard.clock() + 1, float(self.guard.state['items'].get(key, 0)))
        self.guard.save()

    def rotate(self):
        self.state['next_library'] = (self.index + 1) % len(self.libraries)
        self.guard.save()
