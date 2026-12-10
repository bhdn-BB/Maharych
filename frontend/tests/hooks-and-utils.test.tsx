// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { isSupportedInterviewFocus } from "@/lib/interview-focus";
import { interviewTypeLabel, positionLabel } from "@/lib/interview-labels";
import { cn } from "@/lib/utils";

const mocks = vi.hoisted(() => ({
  session: { data: { backendToken: "token", user: { id: "7" } } } as {
    data: { backendToken?: string; user?: { id?: string } } | null;
  },
  api: {
    start: vi.fn(),
    end: vi.fn(),
    getById: vi.fn(),
    getFeedback: vi.fn(),
    list: vi.fn(),
    remove: vi.fn(),
  },
  profileGet: vi.fn(),
}));
vi.mock("next-auth/react", () => ({ useSession: () => mocks.session }));
vi.mock("@/api/interviews/interviews.api", () => ({
  interviewsApi: mocks.api,
}));
vi.mock("@/api/profile/profile.api", () => ({
  profileApi: { get: mocks.profileGet },
}));

import { useBackendToken } from "@/hooks/use-backend-token";
import {
  useDeleteInterview,
  useEndInterview,
  useInterview,
  useInterviewFeedback,
  useInterviewHistory,
  useStartInterview,
} from "@/hooks/use-interview";
import { useIsMobile } from "@/hooks/use-mobile";
import { useProfile } from "@/hooks/use-profile";

function wrapper() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const Wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
  return { client, Wrapper };
}

beforeEach(() => {
  vi.clearAllMocks();
  mocks.session = { data: { backendToken: "token", user: { id: "7" } } };
});

describe("labels and helpers", () => {
  it("maps known keys and passes unknown ones through", () => {
    expect(positionLabel("data")).toBe("Data Science");
    expect(positionLabel("qa")).toBe("qa");
    expect(interviewTypeLabel("system-design")).toBe("System Design");
    expect(interviewTypeLabel("other")).toBe("other");
    expect(isSupportedInterviewFocus("behavioral")).toBe(true);
    expect(isSupportedInterviewFocus("frontend")).toBe(false);
    const hidden = Math.random() > 2;
    expect(cn("p-2", hidden && "hidden", "p-4")).toBe("p-4");
  });
});

describe("session hooks", () => {
  it("returns the backend token or an empty string", () => {
    expect(renderHook(() => useBackendToken()).result.current).toBe("token");
    mocks.session = { data: null };
    expect(renderHook(() => useBackendToken()).result.current).toBe("");
  });

  it("loads the profile only for a signed-in user", async () => {
    mocks.profileGet.mockResolvedValue({ name: "Ada" });
    const { Wrapper } = wrapper();
    const { result } = renderHook(() => useProfile(), { wrapper: Wrapper });
    await waitFor(() => expect(result.current.data).toEqual({ name: "Ada" }));
    expect(mocks.profileGet).toHaveBeenCalledWith("token");

    mocks.session = { data: { backendToken: "token" } };
    const anonymous = renderHook(() => useProfile(), {
      wrapper: wrapper().Wrapper,
    });
    expect(anonymous.result.current.fetchStatus).toBe("idle");
  });
});

describe("useIsMobile", () => {
  it("follows the viewport width", () => {
    let listener: () => void = () => {};
    window.matchMedia = vi.fn().mockReturnValue({
      addEventListener: (_: string, fn: () => void) => (listener = fn),
      removeEventListener: vi.fn(),
    });
    Object.defineProperty(window, "innerWidth", {
      configurable: true,
      value: 500,
    });
    const { result, unmount } = renderHook(() => useIsMobile());
    expect(result.current).toBe(true);
    Object.defineProperty(window, "innerWidth", {
      configurable: true,
      value: 1200,
    });
    act(() => listener());
    expect(result.current).toBe(false);
    unmount();
  });
});

describe("interview hooks", () => {
  it("start and end use the session token", async () => {
    mocks.api.start.mockResolvedValue({ id: "1" });
    mocks.api.end.mockResolvedValue({ id: "1" });
    const { Wrapper } = wrapper();
    const start = renderHook(() => useStartInterview(), { wrapper: Wrapper });
    const end = renderHook(() => useEndInterview(), { wrapper: Wrapper });
    await act(async () => {
      await start.result.current.mutateAsync({ level: "junior" } as never);
      await end.result.current.mutateAsync("1");
    });
    expect(mocks.api.start).toHaveBeenCalledWith({ level: "junior" }, "token");
    expect(mocks.api.end).toHaveBeenCalledWith("1", "token");
  });

  it("loads an interview, its feedback and history", async () => {
    mocks.api.getById.mockResolvedValue({ id: "1", status: "completed" });
    mocks.api.getFeedback.mockResolvedValue({ overall_score: 90 });
    mocks.api.list.mockResolvedValue({ items: [], total: 0 });
    const { Wrapper } = wrapper();
    const interview = renderHook(() => useInterview("1"), { wrapper: Wrapper });
    const feedback = renderHook(() => useInterviewFeedback("1"), {
      wrapper: Wrapper,
    });
    const history = renderHook(() => useInterviewHistory(2), {
      wrapper: Wrapper,
    });
    await waitFor(() =>
      expect(interview.result.current.data?.status).toBe("completed"),
    );
    await waitFor(() =>
      expect(feedback.result.current.data).toEqual({ overall_score: 90 }),
    );
    await waitFor(() =>
      expect(history.result.current.data).toEqual({ items: [], total: 0 }),
    );
    expect(mocks.api.list).toHaveBeenCalledWith("token", 2);

    const notReady = renderHook(() => useInterviewFeedback("1", false), {
      wrapper: Wrapper,
    });
    expect(notReady.result.current.fetchStatus).toBe("idle");
    const noId = renderHook(() => useInterview(null), { wrapper: Wrapper });
    expect(noId.result.current.fetchStatus).toBe("idle");
  });

  it("delete drops the cached interview and refreshes history", async () => {
    mocks.api.remove.mockResolvedValue(undefined);
    const { client, Wrapper } = wrapper();
    client.setQueryData(["interviews", "1"], { id: "1" });
    const invalidate = vi.spyOn(client, "invalidateQueries");
    const { result } = renderHook(() => useDeleteInterview(), {
      wrapper: Wrapper,
    });
    await act(async () => {
      await result.current.mutateAsync("1");
    });
    expect(client.getQueryData(["interviews", "1"])).toBeUndefined();
    expect(invalidate).toHaveBeenCalledWith({
      queryKey: ["interviews", "history"],
    });
  });
});
