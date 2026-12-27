import { useEffect, useRef, useState, type KeyboardEvent } from "react";
import { useSearchParams } from "react-router-dom";
import { getWorkspace } from "../../api/client";
import { podcastApi, type PodcastLibrary } from "../../api/podcasts";
import { EpisodeList } from "../../podcasts/library/EpisodeList";
import { PodcastImport } from "../../podcasts/library/PodcastImport";
import { PodcastLibraryView } from "../../podcasts/library/PodcastLibraryView";
import { PodcastPlaylistEditor } from "../../podcasts/library/PodcastPlaylistEditor";
import { PodcastProduction, PodcastScript } from "../../podcasts/library/PodcastProduction";
import {
  importedEpisodes,
  parseQuestionIds,
  playlistEpisodes,
  readyEpisodes,
  type ImportBatch,
} from "../../podcasts/library/model";
import {
  adjacentEpisode,
  scopeEpisodes,
  shuffleRound,
  type PlaybackScope,
  type StartPodcastPlayback,
} from "../../podcasts/podcastQueue";
import { PodcastDialog, podcastTime } from "../../podcasts/PodcastPlayerDialog";
import { usePodcastAudio } from "../../podcasts/usePodcastAudio";
import { Icon as KitIcon } from "../kit/Icon";
import { ConfirmDialog, LiveWaveform } from "../kit/MotionFeedback";
import { triggerTactile } from "../kit/tactileFeedback";
import { useIsMobile } from "../mobile/useMobileViewport";
import { ButtonLink, chatLink, errorText, QueryState, useAction, useRead } from "./ui";
import "../../podcasts/podcasts.css";
import "../../podcasts/podcastPlayer.css";

const all: PlaybackScope = { kind: "all" };
const empty: PodcastLibrary = { episodes: [], playlists: [] };
type View =
  | { kind: "library" | "import" }
  | { kind: "production"; batch?: ImportBatch }
  | { kind: "playlist" | "edit"; id: number }
  | { kind: "new"; episodeId?: number }
  | { kind: "topic"; topic: string };

const SPEED_PRESETS = [
  { value: 0.8, label: "0.8x" },
  { value: 1.0, label: "1.0x" },
  { value: 1.25, label: "1.25x" },
  { value: 1.5, label: "1.5x" },
] as const;

function formatSpeedLabel(rate: number): string {
  const matched = SPEED_PRESETS.find((item) => Math.abs(item.value - rate) < 0.02);
  return matched ? matched.label : `${Number(rate.toFixed(2))}x`;
}

export default function Podcasts({
  synthesizerOpen,
  onToggleSynthesizer,
}: {
  synthesizerOpen?: boolean;
  onToggleSynthesizer?: () => void;
} = {}) {
  const isMobile = useIsMobile();
  const [params, setParams] = useSearchParams();
  const [view, setView] = useState<View>({ kind: "library" });
  const [showPlayer, setShowPlayer] = useState(false);
  const [showScript, setShowScript] = useState(false);
  const [scope, setScope] = useState<PlaybackScope>(all);
  const [mode, setMode] = useState<"ordered" | "shuffle" | "repeat">("ordered");
  const [order, setOrder] = useState<number[]>([]);
  const [remove, setRemove] = useState<{ kind: "episode" | "playlist"; id: number }>();
  const [creatingPlaylistForEpisode, setCreatingPlaylistForEpisode] = useState(false);
  const [notice, setNotice] = useState("");
  const [progressError, setProgressError] = useState("");
  const positions = useRef(
    new Map<number, { value: number; saved: number | undefined; writing: boolean }>(),
  );
  const workspaceRef = useRef(getWorkspace());
  const action = useAction();
  const resource = useRead<PodcastLibrary>("/podcasts", (data) =>
    data?.episodes.some((ep) => ep.status === "generating" || ep.status === "synthesizing")
      ? 3500
      : false,
  );
  const library = resource.data ?? empty;
  const questions = params.get("questions");
  const linkEpisode = params.get("episode");
  const screen = questions != null ? ({ kind: "import" } as const) : view;
  const activeBatch = screen.kind === "production" ? screen.batch : undefined;
  const batchEpisodes = activeBatch ? importedEpisodes(library.episodes, activeBatch) : [];
  const jobs = activeBatch
    ? batchEpisodes
    : library.episodes.filter((episode) => episode.status !== "ready");
  const needsVoice = screen.kind === "production" &&
    jobs.some((ep) => ep.status === "draft" || ep.status === "audio_failed");
  const voice = useRead<{ tts_configured: boolean }>(needsVoice ? "/audio/capabilities" : null);
  const ready = readyEpisodes(library.episodes);
  const eligible = scopeEpisodes(library, scope);
  const playlist =
    screen.kind === "playlist" || screen.kind === "edit"
      ? library.playlists.find((item) => item.id === screen.id)
      : undefined;
  const queueIds = mode === "shuffle" ? order : eligible.map((episode) => episode.id);

  function persistProgress(id: number, value: number) {
    if (getWorkspace() !== workspaceRef.current) return;
    const stored = positions.current.get(id) ?? { value, saved: undefined, writing: false };
    positions.current.set(id, stored);
    stored.value = Math.floor(value);
    if (stored.writing || stored.saved === stored.value) return;
    stored.writing = true;
    void (async () => {
      try {
        while (stored.saved !== stored.value && getWorkspace() === workspaceRef.current) {
          const next = stored.value;
          await podcastApi.update(id, { position_seconds: next });
          stored.saved = next;
        }
        setProgressError("");
      } catch (error) {
        setProgressError("播放进度保存失败。" + errorText(error));
      } finally {
        stored.writing = false;
      }
    })();
  }

  const audio = usePodcastAudio({
    load: podcastApi.audio,
    regenerate: podcastApi.regenerateStream,
    onRegenerated: () => {
      resource.reload();
    },
    progress: persistProgress,
    ended: () => {
      if (mode === "repeat") {
        audio.seek(0);
        audio.play();
      } else step(1, true);
    },
  });
  const current =
    library.episodes.find((episode) => episode.id === audio.episode?.id) ?? audio.episode;
  const previous = adjacentEpisode(queueIds, eligible, current?.id, -1);
  const next = adjacentEpisode(queueIds, eligible, current?.id, 1);
  const safeDuration = Number.isFinite(audio.duration) && audio.duration > 0 ? audio.duration : 0;
  const safePosition =
    Number.isFinite(audio.position) && audio.position > 0
      ? safeDuration > 0
        ? Math.min(audio.position, safeDuration)
        : audio.position
      : 0;
  const waveProgress = safeDuration > 0 ? Math.min(1, safePosition / safeDuration) : 0;
  const handleWaveSeek =
    safeDuration > 0 ? (ratio: number) => audio.seek(ratio * safeDuration) : undefined;
  const playbackError = audio.error || progressError;
  const playerError = audio.error || action.error || progressError;

  function step(direction: -1 | 1, autoplay: boolean) {
    const episode = direction === 1 ? next : previous;
    if (episode)
      audio.select(
        episode,
        positions.current.get(episode.id)?.value ?? episode.position_seconds,
        autoplay,
      );
  }

  const play: StartPodcastPlayback = (episode, episodes, nextScope) => {
    const shuffled = nextScope.kind === "unfamiliar" || mode === "shuffle";
    if (nextScope.kind === "unfamiliar") setMode("shuffle");
    if (shuffled)
      setOrder(
        shuffleRound(
          episodes.map((item) => item.id),
          episode.id,
        ),
      );
    setScope(nextScope);
    setShowScript(false);
    setShowPlayer(true);
    audio.select(
      episode,
      positions.current.get(episode.id)?.value ?? episode.position_seconds,
      true,
    );
  };
  const linkedPlay = useRef(play);
  useEffect(() => {
    linkedPlay.current = play;
  });
  useEffect(() => {
    if (linkEpisode === null || !resource.data) return;
    const allReady = readyEpisodes(resource.data.episodes);
    const match = /^\d+$/.test(linkEpisode)
      ? allReady.find((episode) => episode.id === Number(linkEpisode))
      : undefined;
    setParams({}, { replace: true });
    if (match) linkedPlay.current(match, allReady, all);
    else setNotice("该节目暂不可播放。");
  }, [linkEpisode, resource.data, setParams]);

  function go(nextView: View) {
    setView(nextView);
    if (questions !== null) setParams({}, { replace: true });
    setNotice("");
  }

  function mutate(change: () => Promise<unknown>, success?: string) {
    return action.run(async () => {
      try {
        await change();
        if (success) setNotice(success);
      } finally {
        resource.reload();
      }
    });
  }

  const playlistItems = playlist
    ? readyEpisodes(playlistEpisodes(library, playlist.episode_ids))
    : [];
  const topicItems =
    screen.kind === "topic" ? ready.filter((episode) => episode.topic === screen.topic) : [];
  const selectableScopes: { label: string; scope: PlaybackScope }[] = [
    { label: "全部节目", scope: all },
    { label: "不熟悉", scope: { kind: "unfamiliar" } },
    ...library.playlists.map((item) => ({
      label: item.name,
      scope: { kind: "playlist" as const, id: item.id },
    })),
    ...[...new Set(ready.map((episode) => episode.topic).filter(Boolean))].map((topic) => ({
      label: topic,
      scope: { kind: "topic" as const, topic },
    })),
    ...(scope.kind === "selection" ? [{ label: "当前所选节目", scope }] : []),
  ];
  function changeMode(value: typeof mode) {
    setMode(value);
    if (value === "shuffle")
      setOrder(
        shuffleRound(
          eligible.map((episode) => episode.id),
          current?.id,
        ),
      );
  }

  function handleSpeedKeyDown(event: KeyboardEvent<HTMLButtonElement>, index: number) {
    let nextIdx = -1;
    if (event.key === "ArrowRight" || event.key === "ArrowDown") {
      nextIdx = (index + 1) % SPEED_PRESETS.length;
    } else if (event.key === "ArrowLeft" || event.key === "ArrowUp") {
      nextIdx = (index - 1 + SPEED_PRESETS.length) % SPEED_PRESETS.length;
    } else if (event.key === "Home") {
      nextIdx = 0;
    } else if (event.key === "End") {
      nextIdx = SPEED_PRESETS.length - 1;
    }
    if (nextIdx >= 0) {
      event.preventDefault();
      triggerTactile("segment");
      audio.setPlaybackRate(SPEED_PRESETS[nextIdx].value);
    }
  }

  return (
    <div className="ial-podcasts podcasts">
      <QueryState
        loading={screen.kind === "library" ? false : resource.loading}
        error={resource.error}
        errorDetail={resource.errorDetail}
        retry={resource.reload}
      />
      {!showPlayer && <QueryState error={action.error} />}
      {notice && <p role="status">{notice}</p>}
      {screen.kind === "library" && (
        <PodcastLibraryView
          library={library}
          loading={resource.loading && !resource.error}
          onImport={() => go({ kind: "import" })}
          onProduction={() => go({ kind: "production" })}
          onNew={() => {
            setCreatingPlaylistForEpisode(false);
            go({ kind: "new" });
          }}
          onPlaylist={(id) => go({ kind: "playlist", id })}
          onTopic={(topic) => go({ kind: "topic", topic })}
          onPlay={play}
          onOpenPlayer={() => setShowPlayer(true)}
          onAdd={(episodeId) => {
            setCreatingPlaylistForEpisode(false);
            go({ kind: "new", episodeId });
          }}
          onDelete={(id) => setRemove({ kind: "episode", id })}
          synthesizerOpen={synthesizerOpen}
          onToggleSynthesizer={onToggleSynthesizer}
        />
      )}
      {screen.kind === "import" && (
        <PodcastImport
          key={questions ?? "new"}
          initialIds={parseQuestionIds(questions)}
          playlists={library.playlists}
          onClose={() => go({ kind: "library" })}
          onImported={(batch) => {
            go({ kind: "production", batch });
            resource.reload();
          }}
        />
      )}
      {screen.kind === "production" && (
        <PodcastProduction
          episodes={jobs}
          onRead={resource.reload}
          audioSetup={needsVoice && !voice.data?.tts_configured && (
            voice.error || voice.loading
              ? <QueryState {...voice} retry={voice.reload} />
              : <div className="podlib-actions">
                  <span className="podlib-note">可先读讲稿，合成音频需设置语音。</span>
                  <ButtonLink to="/settings?tab=models&focus=tts">设置语音合成</ButtonLink>
                </div>
          )}
          waiting={!!activeBatch?.ids.length && !batchEpisodes.length && resource.loading}
          missingQuestions={activeBatch?.skippedCount ?? 0}
          busy={action.busy}
          onBack={() => go({ kind: "library" })}
          onSynthesize={(episodes) =>
            mutate(async () => {
              const results = await Promise.allSettled(
                episodes.map((episode) => podcastApi.synthesize(episode.id)),
              );
              const failed = results.filter((result) => result.status === "rejected").length;
              if (failed) throw new Error(`${failed} 集未能加入合成队列，请检查制作状态后重试。`);
            }, "已提交音频合成。")
          }
          onRetry={(id) => void mutate(() => podcastApi.retry(id))}
          onDelete={(id) => setRemove({ kind: "episode", id })}
          onPlay={play}
        />
      )}
      {screen.kind === "new" &&
        screen.episodeId !== undefined &&
        library.playlists.length > 0 && (
          <section className="ial-panel">
            <div className="ial-toolbar">
              <button className="ial-button" type="button" onClick={() => go({ kind: "library" })}>
                返回节目库
              </button>
              <h2>加入现有歌单</h2>
              <span className="ial-spacer" />
              <button
                className="ial-button"
                type="button"
                aria-expanded={creatingPlaylistForEpisode}
                onClick={() => setCreatingPlaylistForEpisode((open) => !open)}
              >
                {creatingPlaylistForEpisode ? "收起新建歌单" : "+ 新建歌单"}
              </button>
            </div>
            <div className="ial-actions" style={{ marginTop: 12 }}>
              {library.playlists.map((item) => {
                const alreadyIn = item.episode_ids.includes(screen.episodeId!);
                return (
                  <button
                    className="ial-button"
                    type="button"
                    key={item.id}
                    disabled={action.busy || alreadyIn}
                    onClick={() =>
                      void mutate(async () => {
                        await podcastApi.updatePlaylist(item.id, {
                          episode_ids: [...item.episode_ids, screen.episodeId!],
                        });
                        go({ kind: "library" });
                      }, "已加入歌单。")
                    }
                  >
                    {alreadyIn ? `${item.name}（已在歌单）` : item.name}
                  </button>
                );
              })}
            </div>
          </section>
        )}
      {((screen.kind === "new" &&
        (screen.episodeId === undefined ||
          library.playlists.length === 0 ||
          creatingPlaylistForEpisode)) ||
        (screen.kind === "edit" && playlist)) && (
        <PodcastPlaylistEditor
          key={playlist?.id ?? "new"}
          library={library}
          playlist={playlist}
          startingEpisodeId={screen.kind === "new" ? screen.episodeId : undefined}
          busy={action.busy}
          onBack={() => go(playlist ? { kind: "playlist", id: playlist.id } : { kind: "library" })}
          onSave={(name, ids) =>
            void mutate(async () => {
              await (playlist
                ? podcastApi.updatePlaylist(playlist.id, { name, episode_ids: ids })
                : podcastApi.createPlaylist(name, ids));
              go({ kind: "library" });
            }, "歌单已保存。")
          }
          onDelete={() => playlist && setRemove({ kind: "playlist", id: playlist.id })}
        />
      )}
      {(screen.kind === "playlist" || screen.kind === "topic") && (
        <section className="ial-panel">
          <div className="ial-toolbar">
            <button className="ial-button" onClick={() => go({ kind: "library" })}>
              返回节目库
            </button>
            <h2>{screen.kind === "topic" ? screen.topic : (playlist?.name ?? "歌单")}</h2>
            <span className="ial-spacer" />
            {playlist && (
              <button className="ial-button" onClick={() => go({ kind: "edit", id: playlist.id })}>
                管理歌单
              </button>
            )}
          </div>
          {screen.kind === "topic" ? (
            <EpisodeList
              episodes={topicItems}
              onPlay={(episode) =>
                play(episode, topicItems, { kind: "topic", topic: screen.topic })
              }
            />
          ) : (
            playlist && (
              <EpisodeList
                episodes={playlistItems}
                onPlay={(episode) =>
                  play(episode, playlistItems, { kind: "playlist", id: playlist.id })
                }
              />
            )
          )}
          {!(screen.kind === "topic" ? topicItems.length : playlistItems.length) && (
            <QueryState empty="当前范围暂无可播放节目。" />
          )}
        </section>
      )}
      <ConfirmDialog
        open={Boolean(remove)}
        title={remove?.kind === "episode" ? "删除这集播客？" : "删除此歌单？"}
        description={
          remove?.kind === "episode"
            ? "这集节目将从节目库和歌单中移除。"
            : "歌单中的节目仍保存在节目库。"
        }
        confirmLabel={remove?.kind === "episode" ? "删除播客" : "删除歌单"}
        busyLabel="正在删除…"
        cancelLabel="取消"
        danger
        busy={action.busy}
        error={action.error ? errorText(action.error) : null}
        onConfirm={() => {
          if (!remove) return;
          void mutate(async () => {
            if (remove.kind === "episode") {
              await podcastApi.remove(remove.id);
              if (current?.id === remove.id) audio.reset();
            } else {
              await podcastApi.removePlaylist(remove.id);
              go({ kind: "library" });
            }
            setRemove(undefined);
          }, "已删除。");
        }}
        onCancel={() => {
          if (!action.busy) setRemove(undefined);
        }}
      />
      <audio ref={audio.element} preload="auto" hidden />
      {!showPlayer && playbackError && <QueryState error={playbackError} />}
      {current && !showPlayer && (
        <aside className="ial-panel ial-player-bar cp-pod-minibar" aria-label="播客迷你播放器">
          <div className="cp-pod-mini-wave">
            <LiveWaveform
              playing={audio.playing}
              bars={20}
              progress={waveProgress}
              onSeek={handleWaveSeek}
              ariaLabel="拖动或点击波形跳转播放进度"
            />
          </div>
          <button
            type="button"
            className="ial-button ial-primary cp-pod-play-btn"
            disabled={audio.loading}
            aria-label={audio.playing ? "暂停播客" : "播放播客"}
            onClick={() => {
              triggerTactile("press");
              if (audio.playing) audio.pause();
              else audio.play();
            }}
          >
            <KitIcon name={audio.playing ? "pause" : "play"} size={15} />
            <span>{audio.playing ? "暂停" : "播放"}</span>
          </button>
          <button type="button" className="cp-pod-mini-title" onClick={() => setShowPlayer(true)}>
            <strong>{current.title}</strong>
            <small className="cp-tabular">
              {podcastTime(safePosition)} / {podcastTime(safeDuration)}
            </small>
          </button>
          <button
            type="button"
            className="ial-button cp-tabular"
            aria-label="切换倍速"
            onClick={() => {
              triggerTactile("detent");
              const idx = SPEED_PRESETS.findIndex((item) => Math.abs(item.value - audio.playbackRate) < 0.02);
              const nextPreset = idx >= 0 ? SPEED_PRESETS[(idx + 1) % SPEED_PRESETS.length] : SPEED_PRESETS[1];
              audio.setPlaybackRate(nextPreset.value);
            }}
          >
            {formatSpeedLabel(audio.playbackRate)}
          </button>
          <button type="button" className="ial-button" onClick={() => setShowPlayer(true)}>
            展开
          </button>
        </aside>
      )}
      <PodcastDialog name="播客播放器" open={showPlayer} onClose={() => setShowPlayer(false)}>
        <section className="ial-player cp-pod-dialog">
          <div className="ial-toolbar">
            <h2>通勤播客</h2>
            <span className="ial-spacer" />
            <button className="ial-button" onClick={() => setShowPlayer(false)}>
              收起播放器
            </button>
          </div>
          {current && (
            <>
              <div className="cp-pod-hero">
                {current.topic ? <span className="cp-pod-topic-pill">{current.topic}</span> : null}
                <h3>{current.title}</h3>
              </div>
              <div className="cp-pod-wave-stage">
                <LiveWaveform
                  playing={audio.playing}
                  bars={32}
                  progress={waveProgress}
                  onSeek={handleWaveSeek}
                  ariaLabel="播放进度波形条"
                />
                <div className="cp-pod-time-row cp-tabular">
                  <span>{podcastTime(safePosition)}</span>
                  <span className="cp-pod-speed-readout">
                    {formatSpeedLabel(audio.playbackRate)} 倍速
                  </span>
                  <span>{podcastTime(safeDuration)}</span>
                </div>
              </div>
              <label className="ial-player-progress ial-sr-only">
                播放进度
                <input
                  type="range"
                  min="0"
                  step="0.25"
                  max={safeDuration}
                  value={safePosition}
                  disabled={!safeDuration}
                  onChange={(event) => audio.seek(Number(event.target.value))}
                />
              </label>
              <div className="cp-pod-transport">
                {isMobile ? (
                  <button
                    type="button"
                    className="ial-button cp-tabular cp-pod-speed-cycle"
                    aria-label="切换倍速"
                    onClick={() => {
                      triggerTactile("detent");
                      const idx = SPEED_PRESETS.findIndex((item) => Math.abs(item.value - audio.playbackRate) < 0.02);
                      const nextPreset = idx >= 0 ? SPEED_PRESETS[(idx + 1) % SPEED_PRESETS.length] : SPEED_PRESETS[1];
                      audio.setPlaybackRate(nextPreset.value);
                    }}
                  >
                    {formatSpeedLabel(audio.playbackRate)}
                  </button>
                ) : (
                  <button
                    type="button"
                    className="ial-button"
                    disabled={!previous}
                    onClick={() => step(-1, true)}
                  >
                    上一集
                  </button>
                )}
                <button
                  type="button"
                  className="ial-button cp-tabular"
                  disabled={!safeDuration}
                  onClick={() => {
                    triggerTactile("tick");
                    audio.seek(Math.max(0, safePosition - 15));
                  }}
                >
                  {isMobile ? "-15s" : "↺ 15s"}
                </button>
                <button
                  type="button"
                  className="ial-button ial-primary cp-pod-play-main"
                  disabled={audio.loading}
                  aria-label={audio.playing ? "暂停播客" : "播放播客"}
                  onClick={() => {
                    triggerTactile("press");
                    if (audio.playing) audio.pause();
                    else audio.play();
                  }}
                >
                  <KitIcon name={audio.playing ? "pause" : "play"} size={isMobile ? 22 : 16} />
                  {!isMobile && <span>{audio.playing ? "暂停" : "播放"}</span>}
                </button>
                <button
                  type="button"
                  className="ial-button cp-tabular"
                  disabled={!safeDuration}
                  onClick={() => {
                    triggerTactile("tick");
                    audio.seek(Math.min(safeDuration, safePosition + (isMobile ? 30 : 15)));
                  }}
                >
                  {isMobile ? "+30s" : "15s ↻"}
                </button>
                {isMobile ? (
                  <button
                    type="button"
                    className={`ial-button cp-pod-fam-toggle${current.familiarity === "familiar" ? " is-familiar" : ""}`}
                    disabled={action.busy}
                    onClick={() =>
                      void mutate(() =>
                        podcastApi.update(current.id, {
                          familiarity: current.familiarity === "familiar" ? "unfamiliar" : "familiar",
                        }),
                      )
                    }
                  >
                    {current.familiarity === "familiar" ? "熟悉" : "不熟"}
                  </button>
                ) : (
                  <button
                    type="button"
                    className="ial-button"
                    disabled={!next}
                    onClick={() => step(1, true)}
                  >
                    下一集
                  </button>
                )}
              </div>
              <div className="cp-pod-speed-dial">
                {!isMobile && (
                  <div className="cp-pod-speed-block">
                    <span className="cp-pod-speed-label" id="cp-pod-speed-label">
                      播放倍速
                    </span>
                    <div
                      className="cp-pod-speed-pills"
                      role="radiogroup"
                      aria-labelledby="cp-pod-speed-label"
                      data-testid="podcast-speed-pills"
                    >
                      {SPEED_PRESETS.map(({ value, label }, idx) => {
                        const active = Math.abs(audio.playbackRate - value) < 0.02;
                        return (
                          <button
                            key={value}
                            type="button"
                            role="radio"
                            aria-checked={active}
                            className={`cp-pod-speed-pill cp-tabular${active ? " is-active" : ""}`}
                            onKeyDown={(event) => handleSpeedKeyDown(event, idx)}
                            onClick={() => {
                              triggerTactile("segment");
                              audio.setPlaybackRate(value);
                            }}
                          >
                            {label}
                          </button>
                        );
                      })}
                    </div>
                  </div>
                )}
                <ButtonLink to={chatLink("boost", current.topic || current.title)} primary>
                  {isMobile ? "听完了 · 去聊一题同域追问 →" : "听完了 · 去聊天考我一道同域新题 →"}
                </ButtonLink>
              </div>
              <div className="ial-actions" role="group" aria-label="熟悉程度与逐字稿">
                {!isMobile &&
                  (["unfamiliar", "familiar"] as const).map((value) => (
                    <button
                      className="ial-button"
                      key={value}
                      aria-pressed={current.familiarity === value}
                      disabled={action.busy}
                      onClick={() =>
                        void mutate(() => podcastApi.update(current.id, { familiarity: value }))
                      }
                    >
                      {value === "familiar" ? "熟悉" : "不熟悉"}
                    </button>
                  ))}
                {isMobile && (
                  <>
                    <button
                      type="button"
                      className="ial-button"
                      disabled={!previous}
                      onClick={() => step(-1, true)}
                    >
                      上一集
                    </button>
                    <button
                      type="button"
                      className="ial-button"
                      disabled={!next}
                      onClick={() => step(1, true)}
                    >
                      下一集
                    </button>
                  </>
                )}
                <button
                  className="ial-button"
                  aria-expanded={showScript}
                  onClick={() => setShowScript((value) => !value)}
                >
                  {showScript ? "收起逐字稿" : "查看逐字稿"}
                </button>
              </div>
              {showScript && <PodcastScript key={current.id} episode={current} />}
            </>
          )}
          {isMobile ? (
            <details className="cp-m-pod-queue-details">
              <summary>播放范围与顺序</summary>
              <div className="ial-toolbar cp-pod-scope-toolbar">
                <label>
                  播放范围{" "}
                  <select
                    value={selectableScopes.findIndex(
                      (option) => JSON.stringify(option.scope) === JSON.stringify(scope),
                    )}
                    onChange={(event) => {
                      const selected = selectableScopes[Number(event.target.value)]?.scope ?? all;
                      setScope(selected);
                      if (mode === "shuffle")
                        setOrder(
                          shuffleRound(
                            scopeEpisodes(library, selected).map((episode) => episode.id),
                            current?.id,
                          ),
                        );
                    }}
                  >
                    {selectableScopes.map(({ label }, index) => (
                      <option key={index} value={index}>
                        {label}
                      </option>
                    ))}
                  </select>
                </label>
                <label>
                  播放方式{" "}
                  <select
                    value={mode}
                    onChange={(event) => changeMode(event.target.value as typeof mode)}
                  >
                    <option value="ordered">顺序</option>
                    <option value="shuffle">随机</option>
                    <option value="repeat">单集循环</option>
                  </select>
                </label>
                <button
                  className="ial-button"
                  disabled={!eligible.length}
                  onClick={() => {
                    const episode =
                      mode === "shuffle"
                        ? eligible[Math.floor(Math.random() * eligible.length)]
                        : eligible[0];
                    if (episode) play(episode, eligible, scope);
                  }}
                >
                  播放当前范围
                </button>
              </div>
            </details>
          ) : (
            <div className="ial-toolbar cp-pod-scope-toolbar">
              <label>
                播放范围{" "}
                <select
                  value={selectableScopes.findIndex(
                    (option) => JSON.stringify(option.scope) === JSON.stringify(scope),
                  )}
                  onChange={(event) => {
                    const selected = selectableScopes[Number(event.target.value)]?.scope ?? all;
                    setScope(selected);
                    if (mode === "shuffle")
                      setOrder(
                        shuffleRound(
                          scopeEpisodes(library, selected).map((episode) => episode.id),
                          current?.id,
                        ),
                      );
                  }}
                >
                  {selectableScopes.map(({ label }, index) => (
                    <option key={index} value={index}>
                      {label}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                播放方式{" "}
                <select
                  value={mode}
                  onChange={(event) => changeMode(event.target.value as typeof mode)}
                >
                  <option value="ordered">顺序</option>
                  <option value="shuffle">随机</option>
                  <option value="repeat">单集循环</option>
                </select>
              </label>
              <button
                className="ial-button"
                disabled={!eligible.length}
                onClick={() => {
                  const episode =
                    mode === "shuffle"
                      ? eligible[Math.floor(Math.random() * eligible.length)]
                      : eligible[0];
                  if (episode) play(episode, eligible, scope);
                }}
              >
                播放当前范围
              </button>
            </div>
          )}
          {!eligible.length && <QueryState empty="当前范围暂无可播放节目。" />}
          {notice && <p role="status">{notice}</p>}
          <QueryState loading={audio.loading} error={playerError} inlineDetails />
        </section>
      </PodcastDialog>
    </div>
  );
}
