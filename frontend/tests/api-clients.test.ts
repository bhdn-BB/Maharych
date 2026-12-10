import { afterEach, describe, expect, it, vi } from "vitest";
import { authApi } from "@/api/auth/auth.api";
import { getAudioStreamUrl, requestAudioTicket } from "@/api/audio/audio";
import { interviewOptionsApi } from "@/api/interview-options/interview-options.api";
import { interviewsApi } from "@/api/interviews/interviews.api";
import { apiFetch } from "@/lib/fetch";

afterEach(() => vi.unstubAllGlobals());

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });

function mockFetch(...responses: Response[]) {
  const fn = vi.fn(async () => responses.shift() ?? json({}, 500));
  vi.stubGlobal("fetch", fn);
  return fn;
}

const call = (fn: ReturnType<typeof mockFetch>, i = 0) =>
  fn.mock.calls[i] as unknown as [string, RequestInit];

describe("apiFetch", () => {
  it("prefixes /api/v1, adds the bearer token and keeps a custom content type", async () => {
    const fetchMock = mockFetch(json({}));
    await apiFetch("/x", {
      token: "t",
      headers: { "Content-Type": "application/pdf" },
    });
    const [url, init] = call(fetchMock);
    expect(url).toMatch(/\/api\/v1\/x$/);
    expect(init.headers).toMatchObject({
      Authorization: "Bearer t",
      "Content-Type": "application/pdf",
    });
  });

  it("defaults to JSON and sends no token when there is none", async () => {
    const fetchMock = mockFetch(json({}));
    await apiFetch("/x");
    const headers = call(fetchMock)[1].headers as Record<string, string>;
    expect(headers["Content-Type"]).toBe("application/json");
    expect(headers.Authorization).toBeUndefined();
  });
});

describe("authApi", () => {
  it("reports whether the e-mail code is required", async () => {
    mockFetch(json({ verification_required: true }, 202), json({}, 201));
    expect(await authApi.register("a@b.c", "pw")).toEqual({
      verificationRequired: true,
    });
    expect(await authApi.register("a@b.c", "pw")).toEqual({
      verificationRequired: false,
    });
  });

  it("surfaces the server error or a fallback", async () => {
    mockFetch(
      json({ error: "email already registered" }, 409),
      new Response("oops", { status: 500 }),
    );
    await expect(authApi.register("a@b.c", "pw")).rejects.toThrow(
      "email already registered",
    );
    await expect(authApi.register("a@b.c", "pw")).rejects.toThrow(
      "Registration failed",
    );
  });

  it("resends the code", async () => {
    const fetchMock = mockFetch(json({}), json({}, 429));
    await authApi.resendCode("a@b.c");
    expect(JSON.parse(call(fetchMock)[1].body as string)).toEqual({
      email: "a@b.c",
    });
    await expect(authApi.resendCode("a@b.c")).rejects.toThrow(
      "Could not send a new code",
    );
  });
});

describe("audio ticket", () => {
  it("builds a WebSocket URL from the ticket only", () => {
    const url = getAudioStreamUrl("i-1", "a b");
    expect(url).toMatch(
      /^ws.*\/api\/v1\/interviews\/i-1\/audio\?ticket=a%20b$/,
    );
  });

  it("returns the ticket or a readable error", async () => {
    mockFetch(
      json({ ticket: "tk" }),
      json({}),
      json({ error: "not found" }, 404),
    );
    expect(await requestAudioTicket("i-1", "t")).toBe("tk");
    await expect(requestAudioTicket("i-1", "t")).rejects.toThrow(
      "Could not open the interview connection",
    );
    await expect(requestAudioTicket("i-1", "t")).rejects.toThrow("not found");
  });
});

describe("interviewOptionsApi", () => {
  it("drops retired interview focuses", async () => {
    mockFetch(
      json({
        levels: [],
        positions: [],
        focuses: [{ key: "algorithms" }, { key: "frontend-trivia" }],
      }),
      json({}, 500),
    );
    const options = await interviewOptionsApi.getAll();
    expect(options.focuses.map((f) => f.key)).toEqual(["algorithms"]);
    await expect(interviewOptionsApi.getAll()).rejects.toThrow(
      "Failed to fetch interview options",
    );
  });
});

describe("interviewsApi", () => {
  it("starts, ends and loads interviews", async () => {
    const fetchMock = mockFetch(
      json({ id: "1" }),
      json({ id: "1" }),
      json({ id: "1" }),
    );
    await interviewsApi.start(
      { level: "middle", position: "backend", focus: "algorithms" } as never,
      "t",
    );
    await interviewsApi.end("1", "t");
    await interviewsApi.getById("1", "t");
    expect(call(fetchMock, 0)[1].method).toBe("POST");
    expect(call(fetchMock, 1)[0]).toMatch(/\/interviews\/1\/end$/);
    expect(call(fetchMock, 2)[1].method).toBe("GET");
  });

  it("maps errors of start, end and getById", async () => {
    mockFetch(
      json({ error: "profile required" }, 409),
      new Response("", { status: 500 }),
      json({ error: "not found" }, 404),
    );
    await expect(interviewsApi.start({} as never, "t")).rejects.toThrow(
      "profile required",
    );
    await expect(interviewsApi.end("1", "t")).rejects.toThrow("Request failed");
    await expect(interviewsApi.getById("1", "t")).rejects.toThrow("not found");
  });

  it("treats a missing report as not ready", async () => {
    mockFetch(
      json({}, 404),
      json({ overall_score: 80 }),
      json({}, 500),
      new Response(null, { status: 404 }),
      new Response("%PDF", { status: 200 }),
      new Response(null, { status: 500 }),
    );
    expect(await interviewsApi.getFeedback("1", "t")).toBeNull();
    expect(await interviewsApi.getFeedback("1", "t")).toEqual({
      overall_score: 80,
    });
    await expect(interviewsApi.getFeedback("1", "t")).rejects.toThrow();
    expect(await interviewsApi.getReportPDF("1", "t")).toBeNull();
    expect(await (await interviewsApi.getReportPDF("1", "t"))!.text()).toBe(
      "%PDF",
    );
    await expect(interviewsApi.getReportPDF("1", "t")).rejects.toThrow(
      "Could not download PDF report",
    );
  });

  it("deletes idempotently and lists history", async () => {
    const fetchMock = mockFetch(
      new Response(null, { status: 204 }),
      new Response(null, { status: 404 }),
      json({ error: "forbidden" }, 403),
      json({ items: [], total: 0 }),
      json({}, 500),
    );
    await interviewsApi.remove("1", "t");
    await interviewsApi.remove("1", "t");
    await expect(interviewsApi.remove("1", "t")).rejects.toThrow("forbidden");
    expect(await interviewsApi.list("t", 2)).toEqual({ items: [], total: 0 });
    expect(call(fetchMock, 3)[0]).toMatch(/page=2&pageSize=10$/);
    await expect(interviewsApi.list("t")).rejects.toThrow(
      "Could not load interview history",
    );
  });
});
