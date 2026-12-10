// @vitest-environment jsdom
import { act, cleanup, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
  push: vi.fn(),
  error: vi.fn(),
  info: vi.fn(),
  mutate: vi.fn(),
  token: "token",
  get: vi.fn(),
}));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: mocks.push }) }));
vi.mock("sonner", () => ({
  toast: { error: mocks.error, info: mocks.info, success: vi.fn() },
}));
vi.mock("@/hooks/use-backend-token", () => ({
  useBackendToken: () => mocks.token,
}));
vi.mock("@/hooks/use-interview", () => ({
  useStartInterview: () => ({ mutate: mocks.mutate, isPending: false }),
}));

import { useDashboardSelection } from "@/components/pages/dashboard/hooks/useDashboardSelection";
import { profileApi } from "@/api/profile/profile.api";

const options = { levels: [], positions: [], focuses: [] };

beforeEach(() => {
  vi.clearAllMocks();
  mocks.token = "token";
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

function selected() {
  const hook = renderHook(() => useDashboardSelection(options));
  act(() => {
    hook.result.current.setLevel("junior");
    hook.result.current.setPosition("backend");
    hook.result.current.setFocus("algorithms");
    hook.result.current.setLanguage("uk");
  });
  return hook;
}

describe("useDashboardSelection.handleStart", () => {
  it("does nothing until every option is chosen", async () => {
    const { result } = renderHook(() => useDashboardSelection(options));
    await act(() => result.current.handleStart());
    expect(mocks.mutate).not.toHaveBeenCalled();
    expect(mocks.error).not.toHaveBeenCalled();
  });

  it("asks to sign in again without a session", async () => {
    mocks.token = "";
    const { result } = selected();
    await act(() => result.current.handleStart());
    expect(mocks.error).toHaveBeenCalledWith(
      "Your session is not ready. Please sign in again.",
    );
  });

  it("reports a profile that cannot be loaded", async () => {
    vi.spyOn(profileApi, "get").mockRejectedValueOnce(
      new Error("Profile request failed"),
    );
    const { result } = selected();
    await act(() => result.current.handleStart());
    expect(mocks.error).toHaveBeenCalledWith("Profile request failed");
    vi.spyOn(profileApi, "get").mockRejectedValueOnce("offline");
    await act(() => result.current.handleStart());
    expect(mocks.error).toHaveBeenCalledWith("Could not load your profile.");
  });

  it("opens the started interview or reports why it could not start", async () => {
    vi.spyOn(profileApi, "get").mockResolvedValue({ name: "Ada" } as never);
    const { result } = selected();
    mocks.mutate.mockImplementationOnce((_p, h) => h.onSuccess({ id: "abc" }));
    await act(() => result.current.handleStart());
    expect(mocks.push).toHaveBeenCalledWith("/interview/abc");
    mocks.mutate.mockImplementationOnce((_p, h) => h.onError(new Error("")));
    await act(() => result.current.handleStart());
    expect(mocks.error).toHaveBeenCalledWith("Failed to start interview");
  });
});

describe("profileApi errors", () => {
  it("surfaces the server message or a fallback", async () => {
    vi.stubGlobal(
      "fetch",
      vi
        .fn()
        .mockResolvedValueOnce(
          new Response(JSON.stringify({ error: "phone is required" }), {
            status: 400,
          }),
        )
        .mockResolvedValueOnce(new Response("oops", { status: 500 })),
    );
    await expect(profileApi.put({} as never, "t")).rejects.toThrow(
      "phone is required",
    );
    await expect(profileApi.get("t")).rejects.toThrow("Profile request failed");
  });

  it("validates the resume file and reports upload failures", async () => {
    await expect(
      profileApi.parseResume(new File(["x"], "cv.txt"), "t"),
    ).rejects.toThrow("Choose a PDF or DOCX file.");
    await expect(
      profileApi.parseResume(new File([], "cv.pdf"), "t"),
    ).rejects.toThrow("smaller than 5 MiB");

    class Request {
      static outcome: "error" | "timeout" | "abort" | "bad" = "error";
      upload = { onprogress: null, onload: null };
      onerror: null | (() => void) = null;
      ontimeout: null | (() => void) = null;
      onabort: null | (() => void) = null;
      onload: null | (() => void) = null;
      status = 422;
      responseText = "not json";
      open = vi.fn();
      setRequestHeader = vi.fn();
      abort() {
        this.onabort?.();
      }
      send() {
        if (Request.outcome === "error") this.onerror?.();
        if (Request.outcome === "timeout") this.ontimeout?.();
        if (Request.outcome === "bad") this.onload?.();
      }
    }
    vi.stubGlobal("XMLHttpRequest", Request);
    const file = new File(["%PDF"], "cv.pdf");
    await expect(profileApi.parseResume(file, "t")).rejects.toThrow(
      /Could not upload/,
    );
    Request.outcome = "timeout";
    await expect(profileApi.parseResume(file, "t")).rejects.toThrow(
      /took too long/,
    );
    Request.outcome = "bad";
    await expect(profileApi.parseResume(file, "t")).rejects.toThrow(
      "Could not read the resume.",
    );

    Request.outcome = "abort";
    const aborted = new AbortController();
    aborted.abort();
    await expect(
      profileApi.parseResume(file, "t", undefined, aborted.signal),
    ).rejects.toThrow(/cancelled/);
    const later = new AbortController();
    const pending = profileApi.parseResume(file, "t", undefined, later.signal);
    later.abort();
    await expect(pending).rejects.toThrow(/cancelled/);
  });
});
