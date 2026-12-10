// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  act,
  cleanup,
  fireEvent,
  render,
  renderHook,
  screen,
  waitFor,
} from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
  push: vi.fn(),
  token: "token",
  profileGet: vi.fn(),
  mutate: vi.fn(),
  isPending: false,
  error: vi.fn(),
  apiFetch: vi.fn(),
}));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: mocks.push }) }));
vi.mock("next-auth/react", () => ({
  useSession: () => ({
    data: { backendToken: mocks.token, user: { id: "7" } },
  }),
}));
vi.mock("@/hooks/use-backend-token", () => ({
  useBackendToken: () => mocks.token,
}));
vi.mock("@/hooks/use-interview", () => ({
  useStartInterview: () => ({
    mutate: mocks.mutate,
    isPending: mocks.isPending,
  }),
}));
vi.mock("@/api/profile/profile.api", () => ({
  profileApi: { get: mocks.profileGet },
}));
vi.mock("@/lib/fetch", () => ({
  apiFetch: mocks.apiFetch,
  BACKEND_URL: "http://api",
}));
vi.mock("sonner", () => ({
  toast: { error: mocks.error, success: vi.fn(), info: vi.fn() },
}));
// jsdom never finishes exit animations, so AnimatePresence would keep the previous step mounted.
vi.mock("framer-motion", async (importOriginal) => ({
  ...(await importOriginal<typeof import("framer-motion")>()),
  AnimatePresence: ({ children }: { children: ReactNode }) => children,
}));

import { SetupForm } from "@/components/pages/setup/SetupForm";
import { VoiceSelector } from "@/components/pages/setup/components/VoiceSelector";
import { useSetupWizard } from "@/components/pages/setup/hooks/useSetupWizard";

const options = {
  levels: [
    {
      id: 1,
      category: "level",
      key: "junior",
      label: "Junior",
      description: "0–2 years",
      icon: "Rocket",
      sortOrder: 0,
    },
  ],
  positions: [
    {
      id: 2,
      category: "position",
      key: "backend",
      label: "Backend",
      icon: "Server",
      sortOrder: 0,
    },
  ],
  focuses: [
    {
      id: 3,
      category: "focus",
      key: "algorithms",
      label: "Algorithms",
      icon: "Terminal",
      sortOrder: 0,
    },
    {
      id: 4,
      category: "focus",
      key: "frontend-trivia",
      label: "Trivia",
      icon: "Terminal",
      sortOrder: 1,
    },
  ],
};

function Providers({ children }: { children: ReactNode }) {
  return (
    <QueryClientProvider client={new QueryClient()}>
      {children}
    </QueryClientProvider>
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  mocks.token = "token";
  mocks.isPending = false;
  mocks.profileGet.mockResolvedValue({ name: "Ada" });
});
afterEach(cleanup);

describe("SetupForm", () => {
  it("walks through every step and starts the interview", async () => {
    render(<SetupForm options={options as never} />, { wrapper: Providers });
    const next = () =>
      screen.getByRole("button", { name: /Next/ }) as HTMLButtonElement;

    expect(
      screen.getByRole("heading", { name: "Experience Level" }),
    ).toBeTruthy();
    expect(next().disabled).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: /Junior/ }));
    fireEvent.click(next());

    fireEvent.click(await screen.findByRole("button", { name: /Backend/ }));
    fireEvent.click(next());

    expect(
      await screen.findByRole("button", { name: /Algorithms/ }),
    ).toBeTruthy();
    expect(screen.queryByText("Trivia")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /Algorithms/ }));
    fireEvent.click(next());

    fireEvent.click(await screen.findByRole("button", { name: /English/ }));
    fireEvent.click(next());

    expect(await screen.findByText("Interviewer voice")).toBeTruthy();
    fireEvent.click(screen.getByRole("radio", { name: /Daniel/ }));
    mocks.mutate.mockImplementation((_params, handlers) =>
      handlers.onSuccess({ id: "abc" }),
    );
    fireEvent.click(screen.getByRole("button", { name: /Start Interview/ }));
    await waitFor(() =>
      expect(mocks.push).toHaveBeenCalledWith("/interview/abc"),
    );
    expect(mocks.mutate.mock.calls[0][0]).toEqual({
      level: "junior",
      position: "backend",
      focus: "algorithms",
      language: "en",
      voiceId: "daniel",
    });

    fireEvent.click(screen.getByRole("button", { name: /Back/ }));
    expect(
      await screen.findByRole("heading", { name: "Interview Language" }),
    ).toBeTruthy();
  });
});

describe("useSetupWizard.handleStart", () => {
  async function ready() {
    const hook = renderHook(() => useSetupWizard(), { wrapper: Providers });
    act(() => {
      hook.result.current.setLevel("junior");
      hook.result.current.setPosition("backend");
      hook.result.current.setFocus("algorithms");
    });
    return hook;
  }

  it("requires a language and a session", async () => {
    const { result } = await ready();
    await act(() => result.current.handleStart());
    expect(mocks.error).toHaveBeenCalledWith("Choose the interview language.");
    mocks.token = "";
    act(() => result.current.setLanguage("uk"));
    await act(() => result.current.handleStart());
    expect(mocks.error).toHaveBeenCalledWith(
      "Your session is not ready. Please sign in again.",
    );
    expect(mocks.mutate).not.toHaveBeenCalled();
  });

  it("sends a candidate without a profile to the profile page", async () => {
    mocks.profileGet.mockResolvedValue(null);
    const { result } = await ready();
    act(() => result.current.setLanguage("uk"));
    await act(() => result.current.handleStart());
    expect(mocks.push).toHaveBeenCalledWith("/profile");
  });

  it("reports profile and start failures", async () => {
    mocks.profileGet.mockRejectedValueOnce(new Error("profile service down"));
    const { result } = await ready();
    act(() => result.current.setLanguage("uk"));
    await act(() => result.current.handleStart());
    expect(mocks.error).toHaveBeenCalledWith("profile service down");

    mocks.mutate.mockImplementation((_params, handlers) =>
      handlers.onError(new Error("")),
    );
    await act(() => result.current.handleStart());
    expect(mocks.error).toHaveBeenCalledWith("Failed to start interview");
  });

  it("navigates between steps within bounds", async () => {
    const { result } = renderHook(() => useSetupWizard(), {
      wrapper: Providers,
    });
    act(() => result.current.prev());
    expect(result.current.step).toBe(0);
    for (let i = 0; i < 6; i++) act(() => result.current.next());
    expect(result.current.step).toBe(4);
    expect(result.current.canNext()).toBe(true);
  });
});

describe("VoiceSelector", () => {
  it("asks for a language before previewing", () => {
    render(<VoiceSelector value="anna" onChange={vi.fn()} language="" />);
    fireEvent.click(screen.getByRole("button", { name: "Preview Anna" }));
    expect(screen.getByRole("alert").textContent).toMatch(/Choose a language/);
  });

  it("plays and stops a preview and reports failures", async () => {
    const play = vi.fn().mockResolvedValue(undefined);
    const pause = vi.fn();
    vi.stubGlobal(
      "Audio",
      vi.fn(() => ({ play, pause, onended: null })),
    );
    URL.createObjectURL = vi.fn(() => "blob:voice");
    URL.revokeObjectURL = vi.fn();
    mocks.apiFetch.mockResolvedValueOnce(
      new Response(new Blob(["mp3"]), { status: 200 }),
    );
    const onChange = vi.fn();
    render(<VoiceSelector value="anna" onChange={onChange} language="uk" />);

    fireEvent.click(screen.getByRole("button", { name: "Preview Sophia" }));
    await waitFor(() => expect(play).toHaveBeenCalled());
    expect(mocks.apiFetch.mock.calls[0][0]).toBe(
      "/voices/sophia/preview?language=uk",
    );
    fireEvent.click(screen.getByRole("button", { name: "Stop Sophia" }));
    expect(pause).toHaveBeenCalled();

    mocks.apiFetch.mockResolvedValueOnce(new Response(null, { status: 503 }));
    fireEvent.click(screen.getByRole("button", { name: "Preview Alex" }));
    expect((await screen.findByRole("alert")).textContent).toMatch(
      /unavailable/,
    );

    fireEvent.click(screen.getByRole("radio", { name: /Alex/ }));
    expect(onChange).toHaveBeenCalledWith("alex");
    vi.unstubAllGlobals();
  });
});
