// Protected videos and audio are streamed straight by <video>/<audio> with the session cookie.
// Those range requests never pass through the SuperTokens fetch interceptor, so a page that sits
// still while a film plays lets the access token lapse; Chrome then loops on 401 replies and the
// film stalls ("播放不了"). While same-origin /api/ media plays, refresh the session shortly before
// it expires, and if such a player still fails, refresh once and resume at the same position.

export type MediaSessionApi = {
  getAccessTokenPayloadSecurely(): Promise<unknown>;
  attemptRefreshingSession(): Promise<boolean>;
};

type MediaLike = {
  currentSrc?: string; src?: string; currentTime: number;
  load(): void; play(): Promise<void> | void;
  addEventListener(type: string, listener: () => void, options?: { once?: boolean }): void;
};

type DocLike = {
  location: { href: string; origin: string };
  addEventListener(type: string, listener: (event: { target: unknown }) => void, capture: boolean): void;
  removeEventListener(type: string, listener: (event: { target: unknown }) => void, capture: boolean): void;
};

export const MEDIA_SESSION_CHECK_MS = 30_000;
export const MEDIA_SESSION_MARGIN_MS = 5 * 60_000;
export const MEDIA_RETRY_GAP_MS = 60_000;
const KEEP_EVENTS = ["play", "playing", "waiting", "seeking", "timeupdate", "progress"];

const isMedia = (value: unknown): value is MediaLike =>
  !!value && typeof (value as MediaLike).load === "function" && typeof (value as MediaLike).currentTime === "number";

function protectedSource(doc: DocLike, media: MediaLike): boolean {
  const src = media.currentSrc || media.src;
  if (!src) return false;
  try {
    const url = new URL(src, doc.location.href);
    return url.origin === doc.location.origin && url.pathname.startsWith("/api/");
  } catch {
    return false;
  }
}

function expiresAt(payload: unknown): number {
  const exp = payload && typeof payload === "object" ? (payload as { exp?: unknown }).exp : undefined;
  return typeof exp === "number" ? exp * 1000 : 0;
}

export function installMediaSessionKeeper(doc: DocLike, session: MediaSessionApi, clock: () => number = Date.now): () => void {
  let lastCheck = -Infinity;
  let pending: Promise<void> | null = null;
  const retried = new WeakMap<object, number>();

  const keep = (force: boolean): Promise<void> => {
    if (pending) return pending;
    if (!force && clock() - lastCheck < MEDIA_SESSION_CHECK_MS) return Promise.resolve();
    lastCheck = clock();
    pending = (async () => {
      try {
        if (force) { await session.attemptRefreshingSession(); return; }
        // Refreshes by itself when the token has already lapsed.
        const exp = expiresAt(await session.getAccessTokenPayloadSecurely());
        if (exp && exp - clock() < MEDIA_SESSION_MARGIN_MS) await session.attemptRefreshingSession();
      } catch {
        // Signed out or offline: the normal API calls report that.
      }
    })().finally(() => { pending = null; });
    return pending;
  };

  const onActivity = (event: { target: unknown }) => {
    const media = event.target;
    if (isMedia(media) && protectedSource(doc, media)) void keep(false);
  };

  const onError = (event: { target: unknown }) => {
    const media = event.target;
    if (!isMedia(media) || !protectedSource(doc, media)) return;
    const last = retried.get(media);
    if (last !== undefined && clock() - last < MEDIA_RETRY_GAP_MS) return;
    retried.set(media, clock());
    const at = media.currentTime;
    void keep(true).then(() => {
      if (at > 0) media.addEventListener("loadedmetadata", () => {
        media.currentTime = at;
        void Promise.resolve(media.play()).catch(() => undefined);
      }, { once: true });
      media.load();
    });
  };

  for (const type of KEEP_EVENTS) doc.addEventListener(type, onActivity, true);
  doc.addEventListener("error", onError, true);
  return () => {
    for (const type of KEEP_EVENTS) doc.removeEventListener(type, onActivity, true);
    doc.removeEventListener("error", onError, true);
  };
}
