// @vitest-environment jsdom
import { act, cleanup, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
  push: vi.fn(),
  error: vi.fn(),
  success: vi.fn(),
  mutate: vi.fn(),
  cleanup: vi.fn(),
  toggleRecording: vi.fn(),
  stream: {
    connected: true,
    currentQuestion: 1,
    waitingForQuestion: false,
    processing: false,
    messages: [{ id: 1, type: "AI_TEXT" }] as { id: number; type: string }[],
    error: null as string | null,
    stage: "questioning",
  },
  status: "in_progress",
}));

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: mocks.push }) }));
vi.mock("sonner", () => ({
  toast: { error: mocks.error, success: mocks.success },
}));
vi.mock("@/hooks/use-interview", () => ({
  useInterview: () => ({
    data: { id: "id", status: mocks.status },
    isLoading: false,
  }),
  useEndInterview: () => ({ mutate: mocks.mutate, isPending: false }),
}));
vi.mock("@/hooks/use-audio-stream", () => ({
  useAudioStream: () => ({
    ...mocks.stream,
    reconnect: vi.fn(),
    replayAudio: vi.fn(),
    stopAudio: vi.fn(),
    recordingSeconds: 0,
    totalQuestions: 5,
    recording: false,
    canRecord: true,
    toggleRecording: mocks.toggleRecording,
    cleanup: mocks.cleanup,
  }),
}));

import { useInterviewSession } from "@/components/pages/interview/hooks/useInterviewSession";

beforeEach(() => {
  vi.clearAllMocks();
  window.sessionStorage.clear();
  mocks.status = "in_progress";
  Object.assign(mocks.stream, { error: null, stage: "questioning" });
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.restoreAllMocks();
});

it("restores the saved clock and keeps counting while storage fails", () => {
  vi.useFakeTimers();
  window.sessionStorage.setItem("interview-time:id", "42");
  const { result } = renderHook(() => useInterviewSession("id"));
  expect(result.current.time).toBe(42);

  vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
    throw new Error("quota");
  });
  act(() => vi.advanceTimersByTime(2000));
  expect(result.current.time).toBe(44);
});

it("starts from zero when storage is unavailable", () => {
  vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
    throw new Error("blocked");
  });
  const { result } = renderHook(() => useInterviewSession("id"));
  expect(result.current.time).toBe(0);
});

it("warns before leaving an unfinished interview, but not after ending it", () => {
  const { result } = renderHook(() => useInterviewSession("id"));
  const leave = () => {
    const event = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(event);
    return event.defaultPrevented;
  };
  expect(leave()).toBe(true);
  act(() => result.current.handleEnd());
  expect(leave()).toBe(false);
});

it("ends the interview once and opens the result", () => {
  mocks.mutate.mockImplementation((_id, handlers) => handlers.onSuccess());
  const { result } = renderHook(() => useInterviewSession("id"));
  act(() => result.current.handleEnd());
  act(() => result.current.handleEnd()); // a second click is ignored
  expect(mocks.mutate).toHaveBeenCalledTimes(1);
  expect(mocks.cleanup).toHaveBeenCalled();
  expect(mocks.success).toHaveBeenCalledWith("Interview ended");
  expect(mocks.push).toHaveBeenCalledWith("/interview/id/result");
});

it("allows another attempt after ending failed", () => {
  mocks.mutate.mockImplementation((_id, handlers) =>
    handlers.onError(new Error("")),
  );
  const { result } = renderHook(() => useInterviewSession("id"));
  act(() => result.current.handleEnd());
  expect(mocks.error).toHaveBeenCalledWith("Failed to end interview");
  act(() => result.current.handleEnd());
  expect(mocks.mutate).toHaveBeenCalledTimes(2);
});

it("ends automatically when the AI finishes and reports stream errors", () => {
  Object.assign(mocks.stream, { stage: "finished", error: "Connection lost" });
  renderHook(() => useInterviewSession("id"));
  expect(mocks.mutate).toHaveBeenCalledTimes(1);
  expect(mocks.error).toHaveBeenCalledWith("Connection lost");
});

it("toggles the microphone through the stream", () => {
  const { result } = renderHook(() => useInterviewSession("id"));
  act(() => result.current.handleMicToggle());
  expect(mocks.toggleRecording).toHaveBeenCalled();
});
