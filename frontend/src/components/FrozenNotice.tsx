import { useEffect, useState, type ReactElement } from "react";

import { fetchStatus, type Status } from "@infrastructure/api/status";

/**
 * FrozenNotice — banner shown while the project is hibernated: the crawler is
 * off, so copy availability is no longer reliable. Renders nothing when the
 * system is awake or the status can't be read (a banner must never be the
 * thing that breaks a page).
 */

interface Props {
  apiBaseUrl: string;
}

function formatDate(iso: string): string {
  const date = new Date(`${iso}T00:00:00Z`);
  if (Number.isNaN(date.getTime())) return iso;
  return new Intl.DateTimeFormat("es-ES", {
    day: "numeric",
    month: "long",
    year: "numeric",
    timeZone: "UTC",
  }).format(date);
}

export function FrozenNotice({ apiBaseUrl }: Props): ReactElement | null {
  const [status, setStatus] = useState<Status | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    fetchStatus(apiBaseUrl, controller.signal).then(
      (s) => setStatus(s),
      () => undefined,
    );
    return () => controller.abort();
  }, [apiBaseUrl]);

  if (status === null || status.frozen_since === null) return null;
  return (
    <div
      role="status"
      className="border-b border-border bg-card px-4 py-2 text-center text-sm text-muted-foreground"
    >
      Datos congelados desde el {formatDate(status.frozen_since)}: el catálogo sigue consultable,
      pero la disponibilidad de copias puede estar desactualizada.
      {!status.semantic_search &&
        " La búsqueda semántica está desactivada; la de palabras clave funciona."}
    </div>
  );
}
