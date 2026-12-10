// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { createRef } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({ session: {} as Record<string, unknown> }));
vi.mock("next/navigation", () => ({ useParams: () => ({ id: "i-1" }) }));
vi.mock("@/components/pages/interview/hooks/useInterviewSession", () => ({
  useInterviewSession: () => mocks.session,
}));

import { InterviewPage } from "@/components/pages/interview/InterviewPage";
import { ChatPanel } from "@/components/pages/interview/components/ChatPanel";
import { InterviewHeader } from "@/components/pages/interview/components/InterviewHeader";

function session(overrides: Record<string, unknown> = {}) {
  return {
    interview: {
      id: "i-1",
      level: "middle",
      position: "backend",
      status: "in_progress",
    },
    reconnect: vi.fn(),
    replayAudio: vi.fn(),
    stopAudio: vi.fn(),
    recordingSeconds: 0,
    streamError: "",
    isLoading: false,
    isInProgress: true,
    time: 65,
    micOn: false,
    canRecord: true,
    processing: false,
    waitingForQuestion: false,
    questionPlaying: false,
    handleMicToggle: vi.fn(),
    connected: true,
    messages: [],
    currentQuestion: 1,
    totalQuestions: 5,
    chatEndRef: createRef<HTMLDivElement>(),
    handleEnd: vi.fn(),
    isEnding: false,
    clockPaused: false,
    ...overrides,
  };
}

beforeEach(() => {
  Element.prototype.scrollIntoView ??= vi.fn();
});
afterEach(cleanup);

describe("InterviewPage", () => {
  it("shows a loader and a not-found state", () => {
    mocks.session = session({ isLoading: true });
    const { container, unmount } = render(<InterviewPage />);
    expect(container.querySelector(".animate-spin")).toBeTruthy();
    unmount();

    mocks.session = session({ interview: null });
    render(<InterviewPage />);
    expect(screen.getByText("Interview not found")).toBeTruthy();
    expect(
      screen
        .getByRole("link", { name: "Back to my interviews" })
        .getAttribute("href"),
    ).toBe("/dashboard");
  });

  it("wires replay, stop audio and the question counter", () => {
    mocks.session = session({ questionPlaying: true, currentQuestion: 2 });
    render(<InterviewPage />);
    fireEvent.click(screen.getByRole("button", { name: /Replay question/ }));
    fireEvent.click(screen.getByRole("button", { name: /Stop audio/ }));
    const s = mocks.session as ReturnType<typeof session>;
    expect(s.replayAudio).toHaveBeenCalled();
    expect(s.stopAudio).toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: "Reconnect" })).toBeNull();
    expect(screen.getByText("Reading the question aloud…")).toBeTruthy();
  });

  it("offers reconnect after a stream error and shows the recording timer", () => {
    mocks.session = session({
      streamError: "Connection lost",
      micOn: true,
      recordingSeconds: 42,
    });
    render(<InterviewPage />);
    expect(screen.getByRole("alert").textContent).toBe("Connection lost");
    expect(screen.getByText("Recording: 42/120 s")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Reconnect" }));
    expect(
      (mocks.session as ReturnType<typeof session>).reconnect,
    ).toHaveBeenCalled();
    expect(
      (
        screen.getByRole("button", {
          name: /Replay question/,
        }) as HTMLButtonElement
      ).disabled,
    ).toBe(true);
  });

  it("covers the connecting and evaluating states", () => {
    mocks.session = session({ connected: false, currentQuestion: 0 });
    const { unmount } = render(<InterviewPage />);
    expect(screen.getByText("Connecting...")).toBeTruthy();
    expect(screen.getByText("Connecting to AI...")).toBeTruthy();
    unmount();
    mocks.session = session({ processing: true, currentQuestion: 3 });
    render(<InterviewPage />);
    expect(screen.getByText("Evaluating your answer…")).toBeTruthy();
  });
});

describe("InterviewPage camera status", () => {
  it("shows an error state and a preparing state", () => {
    mocks.session = session({
      streamError: "Microphone failed",
      micOn: false,
      processing: false,
    });
    const { unmount } = render(<InterviewPage />);
    expect(screen.getByRole("alert").textContent).toBe("Microphone failed");
    unmount();
    mocks.session = session({ currentQuestion: 0, connected: true });
    render(<InterviewPage />);
    expect(screen.getAllByText(/Preparing/i).length).toBeGreaterThan(0);
  });
});

describe("ChatPanel", () => {
  it("renders candidate, interviewer and stage messages", () => {
    const messages = [
      { id: "1", type: "AI_TEXT", text: "**Explain** indexes" },
      {
        id: "2",
        type: "TRANSCRIPTION",
        transcription: "B-trees speed up lookups",
      },
      { id: "3", type: "STAGE_UPDATE", stage: "follow_up" },
    ];
    render(
      <ChatPanel
        connected
        processing={false}
        waitingForQuestion={false}
        messages={messages as never}
        chatEndRef={createRef()}
      />,
    );
    expect(screen.getByText("Ready for your answer")).toBeTruthy();
    expect(screen.getByText("Explain").tagName).toBe("STRONG");
    expect(screen.getByText("You")).toBeTruthy();
    expect(screen.getByText("Stage: follow_up")).toBeTruthy();
  });

  it("describes waiting states before the first question", () => {
    const { rerender } = render(
      <ChatPanel
        connected
        processing={false}
        waitingForQuestion
        messages={[]}
        chatEndRef={createRef()}
      />,
    );
    expect(screen.getByText("Preparing the question…")).toBeTruthy();
    expect(screen.getByText("AI is preparing...")).toBeTruthy();
    rerender(
      <ChatPanel
        connected={false}
        processing={false}
        waitingForQuestion={false}
        messages={[]}
        chatEndRef={createRef()}
      />,
    );
    expect(screen.getByText("Waiting for connection…")).toBeTruthy();
    rerender(
      <ChatPanel
        connected
        processing={false}
        waitingForQuestion={false}
        messages={[]}
        chatEndRef={createRef()}
      />,
    );
    expect(screen.getByText("Preparing the question…")).toBeTruthy();
  });
});

describe("InterviewHeader", () => {
  it("asks for confirmation before ending", async () => {
    const onEnd = vi.fn();
    render(
      <InterviewHeader
        isInProgress
        connected
        time={125}
        clockPaused
        onEnd={onEnd}
        isEnding={false}
      />,
    );
    expect(screen.getByText("02:05")).toBeTruthy();
    expect(screen.getByText("paused")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /End Interview/ }));
    expect(await screen.findByText("End the interview now?")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "End interview" }));
    expect(onEnd).toHaveBeenCalled();
  });

  it("shows a completed session without a live indicator", () => {
    render(
      <InterviewHeader
        isInProgress={false}
        connected={false}
        time={0}
        onEnd={vi.fn()}
        isEnding
      />,
    );
    expect(screen.getByText("Completed")).toBeTruthy();
    expect(screen.queryByText("Connected")).toBeNull();
    expect(
      (screen.getByRole("button", { name: /End/ }) as HTMLButtonElement)
        .disabled,
    ).toBe(true);
  });
});
