import type { ReactNode } from "react";
import { useT } from "../../i18n";
import { useAppQuery } from "../../query/client";
import { resourceQuery } from "../../query/keys";
import { errorText } from "./model";
import arrow from "./assets/arrow.svg";
import check from "./assets/check.svg";
import chevron from "./assets/chevron.svg";
import moon from "./assets/moon.svg";
import paperclip from "./assets/paperclip.svg";
import slash from "./assets/slash.svg";
import target from "./assets/target.svg";

const icons = { arrow, check, chevron, moon, paperclip, slash, target };

function Icon({ name }: { name: keyof typeof icons }) {
  return <img className="ia-chat-icon" src={icons[name]} alt="" width={16} height={16} />;
}

export function Card({
  title,
  icon = "target",
  detail,
  children,
}: {
  title: string;
  icon?: keyof typeof icons;
  detail?: string;
  children: ReactNode;
}) {
  return (
    <section className="ia-chat-card">
      <header className="ia-chat-card-head">
        <span className="ia-chat-card-icon">
          <Icon name={icon} />
        </span>
        <h3>{title}</h3>
        {detail && <small>{detail}</small>}
      </header>
      {children}
    </section>
  );
}

export function ReadCard<T>({
  path,
  title,
  render,
}: {
  path: string;
  title: string;
  render: (data: T) => ReactNode;
}) {
  const t = useT();
  const query = useAppQuery({ ...resourceQuery<T>(path), staleTime: 0 });
  return (
    <Card title={title}>
      {query.isPending && <p role="status">{t("interview.loading")}</p>}
      {query.isError && (
        <div role="alert">
          <p>{errorText(query.error)}</p>
          <button type="button" onClick={() => void query.refetch()}>{t("interview.reload")}</button>
        </div>
      )}
      {query.isSuccess && render(query.data)}
    </Card>
  );
}
