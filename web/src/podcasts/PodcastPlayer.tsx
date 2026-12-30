import { useCallback, useEffect, useState, type ReactNode } from 'react';
import { useLocation } from 'react-router-dom';
import { getWorkspace } from '../api/client';
import { podcastApi } from '../api/podcasts';
import { PodcastPlaybackProvider } from './PodcastPlayback';
import { parsePositiveEpisodeId, podcastPlayRequested } from './podcastStore';

export function WorkspacePodcastPlayer({ children }: { children: ReactNode }) {
  const { pathname } = useLocation();
  const onPodcasts = /^\/(?:library\/)?podcasts\/?$/.test(pathname);
  const [opened, setOpened] = useState(onPodcasts);
  const [pendingEpisodeId, setPendingEpisodeId] = useState<number | null>(null);
  const clearPendingEpisode = useCallback(() => setPendingEpisodeId(null), []);
  useEffect(() => {
    if (onPodcasts) setOpened(true);
  }, [onPodcasts]);
  useEffect(() => {
    if (typeof window === 'undefined') return;
    const onPlayRequest = (event: Event) => {
      const eid = parsePositiveEpisodeId((event as CustomEvent<{ episodeId?: unknown }>).detail?.episodeId);
      if (eid === null) return;
      setOpened(true);
      setPendingEpisodeId(eid);
    };
    window.addEventListener(podcastPlayRequested, onPlayRequest);
    return () => window.removeEventListener(podcastPlayRequested, onPlayRequest);
  }, []);
  // Keep children permanently in fragment slot 0 so activating the player from /chat never remounts ChatWorkspace.
  return (
    <>
      {children}
      {(opened || onPodcasts) && (
        <PodcastPlayerProvider
          pendingEpisodeId={pendingEpisodeId}
          onPendingHandled={clearPendingEpisode}
        />
      )}
    </>
  );
}

function PodcastPlayerProvider({
  pendingEpisodeId,
  onPendingHandled,
}: {
  pendingEpisodeId: number | null;
  onPendingHandled: () => void;
}) {
  const workspace = getWorkspace();
  return (
    <PodcastPlaybackProvider
      workspace={workspace}
      pendingEpisodeId={pendingEpisodeId}
      onPendingHandled={onPendingHandled}
      access={{
        isCurrent: () => getWorkspace() === workspace,
        library: podcastApi.library,
        script: podcastApi.script,
        audio: podcastApi.audio,
        update: podcastApi.update,
      }}
    />
  );
}
