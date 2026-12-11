"""Pagination rules shared by the web process and the isolated F2 runtime."""


class PagePolicy:
    def __init__(self, mode, known_ids, max_pages=None, stop_after_known=6):
        self.known = set(known_ids)
        self.mode = 'recent' if mode == 'incremental' and not self.known else mode
        self.limit = (max(1,min(500,int(max_pages))) if max_pages is not None else
                      3 if self.mode == 'recent' else 500)
        self.stop_after = stop_after_known
        self.count = self.streak = 0

    def stop(self, ids):
        known_page = bool(ids)
        reached = False
        for wid in ids:
            if wid not in self.known:
                self.streak = 0
                known_page = False
            elif self.count >= 3:
                self.streak += 1
            self.count += 1
            reached |= self.streak >= self.stop_after
        return self.mode == 'incremental' and (reached or (known_page and self.count > 3))
