import { render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { FrozenNotice } from "../src/components/FrozenNotice";
import { fetchStatus, StatusSchema } from "../src/infrastructure/api/status";

function mockStatus(body: unknown, ok = true): void {
  (globalThis.fetch as ReturnType<typeof vi.fn>).mockResolvedValue({
    ok,
    status: ok ? 200 : 503,
    json: async () => body,
  });
}

beforeEach(() => vi.stubGlobal("fetch", vi.fn()));
afterEach(() => vi.unstubAllGlobals());

describe("fetchStatus", () => {
  it("reads /api/status", async () => {
    mockStatus({ frozen_since: "2026-12-20", semantic_search: false });
    const status = await fetchStatus("http://api.test");
    expect(status).toEqual({ frozen_since: "2026-12-20", semantic_search: false });
    expect((globalThis.fetch as ReturnType<typeof vi.fn>).mock.calls[0]?.[0]).toBe(
      "http://api.test/api/status",
    );
  });

  it("throws on a non-2xx response", async () => {
    mockStatus({}, false);
    await expect(fetchStatus("http://api.test")).rejects.toThrow(/503/);
  });

  it("rejects a malformed payload", () => {
    expect(() => StatusSchema.parse({ frozen_since: 5 })).toThrow();
  });
});

describe("FrozenNotice", () => {
  it("shows the freeze date when the system is frozen", async () => {
    mockStatus({ frozen_since: "2026-12-20", semantic_search: false });
    render(<FrozenNotice apiBaseUrl="http://api.test" />);
    const notice = await screen.findByRole("status");
    expect(notice).toHaveTextContent(/datos congelados desde el 20 de diciembre de 2026/i);
    expect(notice).toHaveTextContent(/disponibilidad/i);
    expect(notice).toHaveTextContent(/búsqueda semántica/i);
  });

  it("omits the semantic-search remark when it still works", async () => {
    mockStatus({ frozen_since: "2026-12-20", semantic_search: true });
    render(<FrozenNotice apiBaseUrl="http://api.test" />);
    const notice = await screen.findByRole("status");
    expect(notice).not.toHaveTextContent(/búsqueda semántica/i);
  });

  it("renders nothing when the system is awake", async () => {
    mockStatus({ frozen_since: null, semantic_search: true });
    const { container } = render(<FrozenNotice apiBaseUrl="http://api.test" />);
    await waitFor(() => expect(globalThis.fetch).toHaveBeenCalled());
    expect(container).toBeEmptyDOMElement();
  });

  it("renders nothing when the status cannot be read", async () => {
    (globalThis.fetch as ReturnType<typeof vi.fn>).mockRejectedValue(new Error("down"));
    const { container } = render(<FrozenNotice apiBaseUrl="http://api.test" />);
    await waitFor(() => expect(globalThis.fetch).toHaveBeenCalled());
    expect(container).toBeEmptyDOMElement();
  });
});
