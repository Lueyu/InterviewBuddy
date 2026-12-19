import { useEffect, useState, type ReactNode } from 'react';
import { useLocation } from 'react-router-dom';
import { getWorkspace } from '../api/client';
import { podcastApi } from '../api/podcasts';
import { PodcastPlaybackProvider } from './PodcastPlayback';

export function WorkspacePodcastPlayer({ children }: { children: ReactNode }) {
  const { pathname } = useLocation();
  const onPodcasts = /^\/(?:library\/)?podcasts\/?$/.test(pathname);
  const [opened, setOpened] = useState(onPodcasts);
  useEffect(() => {
    if (onPodcasts) setOpened(true);
  }, [onPodcasts]);
  if (!opened && !onPodcasts) return <>{children}</>;
  return <PodcastPlayerProvider>{children}</PodcastPlayerProvider>;
}

function PodcastPlayerProvider({ children }: { children: ReactNode }) {
  const workspace = getWorkspace();
  return (
    <PodcastPlaybackProvider
      workspace={workspace}
      access={{
        isCurrent: () => getWorkspace() === workspace,
        library: podcastApi.library,
        script: podcastApi.script,
        audio: podcastApi.audio,
        update: podcastApi.update,
      }}
    >
      {children}
    </PodcastPlaybackProvider>
  );
}
