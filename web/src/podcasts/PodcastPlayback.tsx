import {
  createContext, useEffect, useMemo, useRef, useState, type ReactNode,
} from 'react';
import type { Familiarity, PodcastEpisode } from '../api/podcasts';
import { PodcastCards, PodcastDialog, podcastTime } from './PodcastPlayerDialog';
import {
  adjacentEpisode, playbackScopeKey, scopeEpisodes, shuffleRound,
  type PlaybackLibrary, type PlaybackScope, type StartPodcastPlayback,
} from './podcastQueue';
import {
  clearPodcastResume, parsePositiveEpisodeId, podcastLibraryChanged, readPodcastResume, rememberPodcastResume,
  type EpisodePatch, type Resume,
} from './podcastStore';
import { usePodcastAudio } from './usePodcastAudio';
import './podcastPlayer.css';

type Player = {
  play: StartPodcastPlayback;
  open: () => void;
};
const PlayerContext = createContext<Player | null>(null);
const allScope: PlaybackScope = { kind: 'all' };
const emptyLibrary: PlaybackLibrary = { episodes: [], playlists: [] };
const noEpisodes = '这个范围没有可播放的节目，请换一个范围。';
const SPEED_OPTIONS = [
  { value: 0.8, label: '0.8x' },
  { value: 1.0, label: '1.0x' },
  { value: 1.25, label: '1.25x' },
  { value: 1.5, label: '1.5x' },
] as const;

type WorkspaceAccess = {
  isCurrent: () => boolean;
  library: () => Promise<PlaybackLibrary>;
  audio: (id: number, signal: AbortSignal) => Promise<Blob>;
  script: (id: number) => Promise<{ script: string }>;
  update: (id: number, patch: EpisodePatch, signal: AbortSignal) => Promise<unknown>;
};

export function PodcastPlaybackProvider({
  children,
  workspace,
  access,
  pendingEpisodeId,
  onPendingHandled,
}: {
  children?: ReactNode;
  workspace: string;
  access: WorkspaceAccess;
  pendingEpisodeId?: number | null;
  onPendingHandled?: () => void;
}) {
  return (
    <ScopedPlayer
      key={workspace}
      workspace={workspace}
      access={access}
      pendingEpisodeId={pendingEpisodeId}
      onPendingHandled={onPendingHandled}
    >
      {children}
    </ScopedPlayer>
  );
}

function ScopedPlayer({
  workspace,
  access,
  children,
  pendingEpisodeId,
  onPendingHandled,
}: {
  workspace: string;
  access: WorkspaceAccess;
  children?: ReactNode;
  pendingEpisodeId?: number | null;
  onPendingHandled?: () => void;
}) {
  const [library, setLibrary] = useState<PlaybackLibrary>();
  const [fallback, setFallback] = useState<PlaybackLibrary>(emptyLibrary);
  const [patches, setPatches] = useState<Record<number, EpisodePatch>>({});
  const [scope, setScope] = useState<PlaybackScope>(allScope);
  const [selection, setSelection] = useState<Extract<PlaybackScope, { kind: 'selection' }>>();
  const [order, setOrder] = useState<'ordered' | 'shuffle'>('ordered');
  const [shuffled, setShuffled] = useState<number[]>([]);
  const [repeat, setRepeat] = useState(false);
  const [visible, setVisible] = useState(false);
  const [transcript, setTranscript] = useState<null | { id: number; text?: string }>(null);
  const [status, setStatus] = useState('');
  const lifetime = useRef<AbortController>();
  const transcriptRequest = useRef<AbortController>();
  const picked = useRef(false);
  const syncTimer = useRef<number>();
  const pendingPatches = useRef<Record<number, EpisodePatch>>({});
  const refreshId = useRef(0);
  const mediaActions = useRef<(action: MediaSessionAction, details: MediaSessionActionDetails) => void>();

  function isCurrent() {
    return !lifetime.current?.signal.aborted && access.isCurrent();
  }

  async function sourceAudio(id: number, signal: AbortSignal) {
    if (!isCurrent()) throw new Error('工作区已切换');
    const audio = await access.audio(id, signal);
    signal.throwIfAborted();
    if (!isCurrent()) throw new Error('工作区已切换');
    return audio;
  }

  const audio = usePodcastAudio({
    load: sourceAudio,
    progress: (id, position, flush) =>
      persist(id, { position_seconds: position }, { id, position }, flush),
    ended: () => {
      if (repeat) audio.play();
      else step(1, true);
    },
  });

  const activeLibrary = useMemo(() => {
    const base = library ?? fallback;
    return {
      ...base,
      episodes: base.episodes.map(episode => ({ ...episode, ...patches[episode.id] })),
    };
  }, [library, fallback, patches]);
  const episode = activeLibrary.episodes.find(item => item.id === audio.episode?.id) ?? audio.episode;
  const eligible = scopeEpisodes(activeLibrary, scope);
  const orderIds = order === 'shuffle' ? shuffled
    : (scope.kind === 'unfamiliar' ? scopeEpisodes(activeLibrary, allScope) : eligible).map(item => item.id);
  const previous = adjacentEpisode(orderIds, eligible, episode?.id, -1);
  const next = adjacentEpisode(orderIds, eligible, episode?.id, 1);
  const topics = [...new Set(activeLibrary.episodes.filter(item => item.status === 'ready').map(item => item.topic))];
  const playlistNameCounts = new Map<string, number>();
  for (const list of activeLibrary.playlists) {
    playlistNameCounts.set(list.name, (playlistNameCounts.get(list.name) ?? 0) + 1);
  }
  const playlistNamePositions = new Map<string, number>();
  const scopeOptions: { scope: PlaybackScope; name: string; label?: string }[] = [
    { scope: allScope, name: '全部节目' },
    { scope: { kind: 'unfamiliar' }, name: '不熟悉的节目', label: '不熟悉的随机听' },
    ...topics.map(topic => ({ scope: { kind: 'topic', topic } as const, name: topic, label: '主题 · ' + topic })),
    ...activeLibrary.playlists.map(({ id, name }) => {
      const count = playlistNameCounts.get(name) ?? 1;
      const position = (playlistNamePositions.get(name) ?? 0) + 1;
      playlistNamePositions.set(name, position);
      const suffix = count > 1 ? '（' + position + '/' + count + '）' : '';
      return { scope: { kind: 'playlist', id } as const, name, label: '歌单 · ' + name + suffix };
    }),
  ];
  if (selection) scopeOptions.push({
    scope: selection, name: selection.source === 'search' ? '搜索结果' : '本次制作',
  });
  const scopeValue = playbackScopeKey(scope);
  if (!scopeOptions.some(option => playbackScopeKey(option.scope) === scopeValue)) {
    scopeOptions.push({ scope, name: scope.kind === 'topic' ? scope.topic : '当前歌单' });
  }

  function flushPending(delay = 0) {
    if (!isCurrent()) return;
    if (delay && syncTimer.current !== undefined) return;
    clearTimeout(syncTimer.current);
    syncTimer.current = window.setTimeout(() => {
      syncTimer.current = undefined;
      const signal = lifetime.current?.signal;
      if (!signal || !isCurrent()) return;
      const batch = Object.entries(pendingPatches.current);
      if (!batch.length) return;
      pendingPatches.current = {};
      void (async () => {
        let sent = 0;
        for (const [rawId, patch] of batch) {
          if (signal.aborted || !isCurrent()) return;
          try {
            await access.update(Number(rawId), patch, signal);
            sent++;
          } catch {
            // Keep UI responsive; next progress tick or action retries online.
          }
        }
        if (sent && isCurrent()) {
          window.dispatchEvent(new CustomEvent(podcastLibraryChanged, { detail: { source: 'player' } }));
        }
      })();
    }, delay);
  }

  function persist(id: number, patch: EpisodePatch, resume?: Resume, flush = true) {
    if (!isCurrent()) return;
    if (resume) rememberPodcastResume(workspace, resume);
    if (Object.keys(patch).length) {
      setPatches(value => ({ ...value, [id]: { ...value[id], ...patch } }));
      pendingPatches.current[id] = { ...pendingPatches.current[id], ...patch };
      flushPending(flush ? 0 : 4500);
    }
  }

  async function refresh(restore = false) {
    if (!isCurrent()) return;
    const signal = lifetime.current?.signal;
    const request = ++refreshId.current;
    const selectionAtRequest = audio.getSelection();
    try {
      const data = await access.library();
      if (signal?.aborted || !isCurrent() || request !== refreshId.current) return;
      const selected = audio.getSelection();
      if (selected && !data.episodes.some(item => item.id === selected.episode.id)) {
        if (selected !== selectionAtRequest) {
          void refresh(restore);
          return;
        }
        audio.reset();
        navigator.mediaSession?.setPositionState?.();
        close();
        setStatus('');
        clearPodcastResume(workspace, selected.episode.id);
      }
      setLibrary(data);
      if (restore && !picked.current) {
        const resting = readPodcastResume(workspace);
        const last = data.episodes.find(item => item.id === resting?.id && item.status === 'ready');
        if (last && resting) {
          picked.current = true;
          audio.select(last, resting.position, false, true);
        }
      }
    } catch {
      // Online library fetch failure leaves current playback uninterrupted.
    }
  }

  const playInlineById = async (targetId: number) => {
    const validId = parsePositiveEpisodeId(targetId);
    if (!isCurrent() || validId === null) return;
    const signal = lifetime.current?.signal;
    const request = ++refreshId.current;
    try {
      const data = await access.library();
      if (signal?.aborted || !isCurrent() || request !== refreshId.current) return;
      setLibrary(data);
      const target = data.episodes.find(item => item.id === validId);
      if (!target) {
        setStatus('未找到指定的播客期数。');
        setVisible(true);
        return;
      }
      if (target.status !== 'ready' || target.audio_expired) {
        setStatus(target.audio_expired ? '该期播客音频已过期，请前往播客库重新生成。' : '该期播客尚未就绪，暂无法播放。');
        setVisible(true);
        return;
      }
      setSelection(undefined);
      setScope(allScope);
      setOrder('ordered');
      setShuffled([]);
      setRepeat(false);
      // Keep the full modal collapsed so chat remains unobstructed while the bottom mini bar opens.
      pick(target, true);
    } catch {
      if (!signal?.aborted && isCurrent()) {
        setStatus('无法加载播客列表，请稍后重试。');
        setVisible(true);
      }
    }
  };
  const playInlineByIdRef = useRef(playInlineById);
  playInlineByIdRef.current = playInlineById;
  const pendingEpisodeIdRef = useRef(pendingEpisodeId);
  pendingEpisodeIdRef.current = pendingEpisodeId;

  const refreshRef = useRef(refresh);
  refreshRef.current = refresh;

  useEffect(() => {
    if (typeof window === 'undefined') return;
    const controller = new AbortController();
    lifetime.current = controller;
    const libraryChanged = (event: Event) => {
      if (!(event instanceof CustomEvent) || event.detail?.source !== 'player') {
        void refreshRef.current(true);
      }
    };
    window.addEventListener(podcastLibraryChanged, libraryChanged);
    // Defer/skip resume restore when an explicit play request is already pending on mount so it never cancels playInlineById.
    if (readPodcastResume(workspace) && parsePositiveEpisodeId(pendingEpisodeIdRef.current) === null && !picked.current) {
      void refreshRef.current(true);
    }
    return () => {
      controller.abort();
      transcriptRequest.current?.abort();
      clearTimeout(syncTimer.current);
      window.removeEventListener(podcastLibraryChanged, libraryChanged);
    };
  }, [workspace]);

  useEffect(() => {
    const id = parsePositiveEpisodeId(pendingEpisodeId);
    if (id === null) return;
    onPendingHandled?.();
    void playInlineByIdRef.current(id);
  }, [onPendingHandled, pendingEpisodeId]);

  function pick(item: PodcastEpisode, autoplay: boolean) {
    picked.current = true;
    if (audio.episode?.id === item.id) {
      if (autoplay) audio.play();
      return;
    }
    transcriptRequest.current?.abort();
    setTranscript(null);
    setStatus('');
    const position = item.position_seconds ?? 0;
    audio.select(item, position, autoplay);
    persist(item.id, {}, { id: item.id, position });
  }

  function step(direction: -1 | 1, autoplay = audio.wantsPlayback()) {
    if (!isCurrent()) return;
    const item = direction === -1 ? previous : next;
    if (item) pick(item, autoplay);
    else if (!eligible.length) setStatus(noEpisodes);
  }

  function chooseScope(nextScope: PlaybackScope) {
    const candidates = scopeEpisodes(activeLibrary, nextScope);
    const nextOrder = nextScope.kind === 'unfamiliar' ? 'shuffle' : order;
    const round = nextOrder === 'shuffle' ? shuffleRound(candidates.map(item => item.id), episode?.id) : [];
    setScope(nextScope);
    setOrder(nextOrder);
    setShuffled(round);
    setRepeat(false);
    setStatus(candidates.length ? '' : noEpisodes);
    if (candidates.length && !candidates.some(item => item.id === episode?.id)) {
      const first = nextOrder === 'shuffle' ? candidates.find(item => item.id === round[0]) : candidates[0];
      if (first) pick(first, audio.wantsPlayback());
    }
  }

  const play: StartPodcastPlayback = (item, queue, nextScope) => {
    if (item.status !== 'ready' || !isCurrent()) return;
    const launch: PlaybackLibrary = {
      episodes: queue.map(candidate => ({ ...candidate, ...patches[candidate.id] })),
      playlists: nextScope.kind === 'playlist' ? [{
        id: nextScope.id,
        name: activeLibrary.playlists.find(list => list.id === nextScope.id)?.name ?? '当前歌单',
        episode_ids: queue.map(candidate => candidate.id),
      }] : [],
    };
    const candidates = scopeEpisodes(launch, nextScope);
    const shuffle = nextScope.kind === 'unfamiliar';
    const round = shuffle ? shuffleRound(candidates.map(candidate => candidate.id), item.id) : [];
    const start = candidates.find(candidate => candidate.id === item.id) ??
      (shuffle ? candidates.find(candidate => candidate.id === round[0]) : candidates[0]);
    setLibrary(data => {
      if (!data) return undefined;
      const known = new Set(scopeEpisodes(data, nextScope).map(candidate => candidate.id));
      return candidates.every(candidate => known.has(candidate.id)) ? data : undefined;
    });
    setFallback(launch);
    setSelection(nextScope.kind === 'selection' ? nextScope : undefined);
    setScope(nextScope);
    setOrder(shuffle ? 'shuffle' : 'ordered');
    setShuffled(round);
    setRepeat(false);
    if (start) pick(start, true);
    else setStatus(noEpisodes);
    setVisible(true);
    void refresh();
  };

  function chooseOrder(nextOrder: 'ordered' | 'shuffle') {
    if (nextOrder !== order && nextOrder === 'shuffle') {
      setShuffled(shuffleRound(eligible.map(item => item.id), episode?.id));
    }
    setOrder(nextOrder);
    setRepeat(false);
  }

  function open() {
    if (!isCurrent()) return;
    setVisible(true);
    void refresh(true);
  }

  function close() {
    setVisible(false);
    transcriptRequest.current?.abort();
    setTranscript(null);
  }

  async function showTranscript() {
    if (!episode || !isCurrent()) return;
    if (transcript) {
      transcriptRequest.current?.abort();
      setTranscript(null);
      return;
    }
    const id = episode.id;
    const controller = new AbortController();
    transcriptRequest.current?.abort();
    transcriptRequest.current = controller;
    setTranscript({ id });
    try {
      const { script } = await access.script(id);
      if (!controller.signal.aborted && isCurrent()) setTranscript({ id, text: script });
    } catch {
      if (!controller.signal.aborted && isCurrent()) setTranscript({ id, text: '暂时无法读取逐字稿，请重试。' });
    }
  }

  function mark(value: Familiarity) {
    if (!episode || episode.familiarity === value) return;
    if (scope.kind === 'unfamiliar' && value === 'familiar') setRepeat(false);
    persist(episode.id, { familiarity: value });
    setStatus(value === 'familiar' ? '已标为熟悉' : '已标为不熟悉');
  }

  useEffect(() => {
    mediaActions.current = (action, detail) => {
      if (!isCurrent()) return;
      if (action === 'play') audio.play();
      if (action === 'pause' || action === 'stop') audio.pause();
      if (action === 'previoustrack') step(-1, true);
      if (action === 'nexttrack') step(1, true);
      if (action === 'seekbackward') audio.seek(audio.position - (detail.seekOffset ?? 15));
      if (action === 'seekforward') audio.seek(audio.position + (detail.seekOffset ?? 15));
      if (action === 'seekto' && detail.seekTime !== undefined) audio.seek(detail.seekTime);
    };
  });

  const episodeId = episode?.id ?? null;
  const episodeTitle = episode?.title ?? '';
  const episodeTopic = episode?.topic ?? '';
  const hasPrevious = Boolean(previous);
  const hasNext = Boolean(next);

  useEffect(() => {
    const session = navigator.mediaSession;
    if (!session || typeof MediaMetadata === 'undefined' || !episodeId) return;
    session.metadata = new MediaMetadata({ title: episodeTitle, artist: 'InterviewBuddy', album: episodeTopic });
    const actions: MediaSessionAction[] = [
      'play', 'pause', 'stop', 'previoustrack', 'nexttrack', 'seekbackward', 'seekforward', 'seekto',
    ];
    const available = (action: MediaSessionAction) => action === 'previoustrack' ? hasPrevious : action === 'nexttrack' ? hasNext : true;
    for (const action of actions) {
      try { session.setActionHandler(action, available(action) ? detail => mediaActions.current?.(action, detail) : null); }
      catch { /* Individual actions vary by browser. */ }
    }
    return () => {
      session.metadata = null;
      session.playbackState = 'none';
      for (const action of actions) {
        try { session.setActionHandler(action, null); } catch { /* Unsupported action. */ }
      }
    };
  }, [episodeId, episodeTitle, episodeTopic, hasPrevious, hasNext]);

  useEffect(() => {
    const session = navigator.mediaSession;
    if (!session || !episodeId) return;
    session.playbackState = audio.playing ? 'playing' : 'paused';
    if (Number.isFinite(audio.duration) && audio.duration > 0 && Number.isFinite(audio.position)) {
      session.setPositionState?.({
        duration: audio.duration,
        position: Math.min(audio.position, audio.duration),
        playbackRate: audio.playbackRate,
      });
    }
  }, [audio.playing, audio.duration, audio.position, audio.playbackRate, episodeId]);

  useEffect(() => {
    if (typeof document === 'undefined' || !document.documentElement) return;
    if (episode) {
      document.documentElement.dataset.podcastMini = 'open';
    } else {
      delete document.documentElement.dataset.podcastMini;
    }
    return () => {
      delete document.documentElement.dataset.podcastMini;
    };
  }, [episode]);

  const toggle = () => audio.playing ? audio.pause() : audio.play();
  const chosen = (value: string) => {
    const option = scopeOptions.find(candidate => playbackScopeKey(candidate.scope) === value);
    if (option) chooseScope(option.scope);
  };
  const orderedEligible = order === 'ordered' ? eligible : orderIds.flatMap(id => {
    const item = eligible.find(candidate => candidate.id === id);
    return item ? [item] : [];
  });

  return <PlayerContext.Provider value={{ play, open }}>
    {children}
    <audio ref={audio.element} preload="auto" hidden />
    {episode && <aside className="podcast-mini podcast-mini-online" aria-label="播客迷你播放器">
      <button type="button" className="podcast-mini-title" onClick={open} aria-label={'打开播放器，' + episode.title}>
        <span aria-hidden="true">♫</span><span><strong>{episode.title}</strong><small>{audio.error || `${podcastTime(audio.position)} / ${podcastTime(audio.duration)}`}</small></span>
      </button>
      <button type="button" className="podcast-icon" onClick={toggle} disabled={audio.loading}
        aria-label={audio.playing ? '暂停' : '播放'}>{audio.playing ? '❚❚' : '▶'}</button>
      <button type="button" className="podcast-icon" onClick={() => step(1)}
        disabled={!next} aria-label="下一集">⏭</button>
    </aside>}
    <PodcastDialog name="播客播放器" open={visible} onClose={close}>
      <header className="podcast-player-header">
        <button type="button" className="podcast-icon" onClick={close} aria-label="收起播放器">⌄</button>
        <h2>通勤播客</h2>
        <span className="podcast-header-spacer" aria-hidden="true" />
      </header>
      {episode && <>
        <PodcastCards episode={episode} previous={previous} next={next} step={step} />
        <div className="podcast-now" aria-live="polite"><h3>{episode.title}</h3><span>{episode.topic}</span></div>
        <div className="podcast-progress">
          <input type="range" min={0} max={audio.duration || 0} step={0.25} value={Math.min(audio.position, audio.duration)}
            disabled={!audio.duration} aria-label="播放进度" aria-valuetext={podcastTime(audio.position)}
            onChange={event => audio.seek(Number(event.target.value))} />
          <div><span>{podcastTime(audio.position)}</span><span>{podcastTime(audio.duration)}</span></div>
        </div>
        <div className="podcast-controls">
          <button type="button" className="podcast-icon" onClick={() => step(-1)} disabled={!previous} aria-label="上一集">⏮</button>
          <button type="button" className="podcast-icon podcast-play" onClick={toggle} disabled={audio.loading}
            aria-label={audio.playing ? '暂停' : '播放'}>{audio.playing ? '❚❚' : '▶'}</button>
          <button type="button" className="podcast-icon" onClick={() => step(1)} disabled={!next} aria-label="下一集">⏭</button>
        </div>
        <div className="podcast-speed-pills" role="radiogroup" aria-label="播放倍速">
          {SPEED_OPTIONS.map(({ value, label }) => {
            const active = Math.abs(audio.playbackRate - value) < 0.02;
            return (
              <button
                key={value}
                type="button"
                role="radio"
                aria-checked={active}
                onClick={() => audio.setPlaybackRate(value)}
              >
                {label}
              </button>
            );
          })}
        </div>
        <div className="podcast-familiarity" role="group" aria-label="这集我">
          <span>{episode.familiarity === 'unmarked' ? '这集我 · 未标记' : '这集我'}</span>
          <button type="button" onClick={() => mark('unfamiliar')} aria-pressed={episode.familiarity === 'unfamiliar'}>不熟悉</button>
          <button type="button" onClick={() => mark('familiar')} aria-pressed={episode.familiarity === 'familiar'}>熟悉</button>
        </div>
        <button type="button" onClick={() => void showTranscript()} aria-expanded={!!transcript} aria-controls="podcast-transcript">逐字稿</button>
        {transcript?.id === episode.id && <section className="podcast-transcript" id="podcast-transcript" aria-label="逐字稿">
          {transcript.text !== undefined ? <p>{transcript.text}</p> : <p role="status">正在读取逐字稿…</p>}
        </section>}
      </>}
      <div className="podcast-settings">
        <label>播放范围
          <select value={scopeValue} onChange={event => chosen(event.target.value)}>
            {scopeOptions.map(option => {
              const key = playbackScopeKey(option.scope);
              return <option key={key} value={key}>{option.label ?? option.name}</option>;
            })}
          </select>
        </label>
        <div className="podcast-modes" role="group" aria-label="播放方式">
          <button type="button" aria-pressed={!repeat && order === 'ordered'} onClick={() => chooseOrder('ordered')}>顺序</button>
          <button type="button" aria-pressed={!repeat && order === 'shuffle'} onClick={() => chooseOrder('shuffle')}>随机</button>
          <button type="button" aria-pressed={repeat} disabled={!episode}
            onClick={() => setRepeat(value => !value)}>单集循环</button>
        </div>
        {!episode && eligible.length > 0 && <button type="button" onClick={() => {
          const first = orderedEligible[0];
          if (first) pick(first, true);
        }}>播放当前范围</button>}
        {!eligible.length && <p className="podcast-empty">{noEpisodes}</p>}
      </div>
      {audio.error && <p role="alert" className="podcast-status">{audio.error}</p>}
      {audio.loading && <p role="status" className="podcast-status">正在读取音频…</p>}
      {status && <p role="status" className="podcast-status">{status}</p>}
    </PodcastDialog>
  </PlayerContext.Provider>;
}
