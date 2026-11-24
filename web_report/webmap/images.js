/* Cache LRU d'ImageBitmap + file de chargement bornée avec annulation. */
export const MAX_BITMAPS = 250;
export const MAX_LOADING = 8;

export class ImageStore {
  constructor(onReady) {
    this.onReady = onReady;
    this.lru = new Map();      // src -> ImageBitmap | HTMLImageElement
    this.failed = new Set();
    this.inflight = new Map(); // src -> { img, cancelled }
    this.queue = [];           // src en attente (ordre de priorité)
    this.wanted = new Set();
  }

  get(src) {
    const v = this.lru.get(src);
    if (v) { this.lru.delete(src); this.lru.set(src, v); }
    return v || null;
  }

  size() { return this.lru.size; }
  hasFailed(src) { return this.failed.has(src); }

  /* Remplace l'ensemble des images voulues (ordre = priorité). Les demandes
   * qui ne sont plus visibles sont retirées de la file ou annulées. */
  want(list) {
    const next = new Set(list);
    this.wanted = next;
    for (const [src, job] of this.inflight) {
      if (!next.has(src)) {
        job.cancelled = true;
        try { job.img.src = ""; } catch (_) { /* ignoré */ }
        this.inflight.delete(src);
      }
    }
    this.queue = list.filter(s =>
      !this.lru.has(s) && !this.failed.has(s) && !this.inflight.has(s));
    this.pump();
  }

  pump() {
    while (this.inflight.size < MAX_LOADING && this.queue.length) {
      this.start(this.queue.shift());
    }
  }

  start(src) {
    const img = new Image();
    const job = { img, cancelled: false };
    this.inflight.set(src, job);
    img.decoding = "async";
    const done = async ok => {
      if (job.cancelled) return;
      this.inflight.delete(src);
      let kept = false;
      if (!ok) {
        this.failed.add(src);
      } else {
        try {
          const bmp = typeof createImageBitmap === "function"
            ? await createImageBitmap(img) : img;
          if (job.cancelled) {
            if (bmp !== img && bmp.close) bmp.close();
            return;
          }
          kept = bmp === img;
          this.put(src, bmp);
        } catch (_) { this.failed.add(src); }
      }
      img.onload = img.onerror = null;
      if (!kept) { try { img.src = ""; } catch (_) { /* ignoré */ } }
      this.pump();
      this.onReady();
    };
    img.onload = () => done(true);
    img.onerror = () => done(false);
    img.src = src;
  }

  put(src, bmp) {
    const old = this.lru.get(src);
    if (old && old !== bmp && old.close) old.close();
    this.lru.delete(src);
    this.lru.set(src, bmp);
    while (this.lru.size > MAX_BITMAPS) {
      const [key, victim] = this.lru.entries().next().value;
      this.lru.delete(key);
      if (victim && typeof victim.close === "function") victim.close();
    }
  }

  clear() {
    for (const v of this.lru.values()) if (v && v.close) v.close();
    this.lru.clear();
  }
}
