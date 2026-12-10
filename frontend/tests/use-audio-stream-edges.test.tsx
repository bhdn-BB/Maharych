// @vitest-environment jsdom
import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
  ticket: vi.fn(async () => "ticket"),
  play: vi.fn(),
  replay: vi.fn(() => false),
  stop: vi.fn(),
  cleanup: vi.fn(),
}));
vi.mock("@/hooks/use-backend-token", () => ({
  useBackendToken: () => "token",
}));
vi.mock("@/api/audio/audio", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/api/audio/audio")>()),
  requestAudioTicket: mocks.ticket,
}));
vi.mock("@/hooks/use-question-audio", () => ({
  useQuestionAudio: () => ({
    play: mocks.play,
    replay: mocks.replay,
    stop: mocks.stop,
    cleanup: mocks.cleanup,
  }),
}));

import {
  QUESTION_TEXT_FALLBACK_MS,
  TURN_HINTS,
  useAudioStream,
} from "@/hooks/use-audio-stream";

class Socket {
  static OPEN = 1;
  static instance: Socket;
  readyState = 1;
  binaryType = "";
  sent: unknown[] = [];
  onopen: (() => void) | null = null;
  onclose: (() => void) | null = null;
  onmessage: ((event: { data: string | ArrayBuffer }) => void) | null = null;
  onerror: (() => void) | null = null;
  constructor() {
    Socket.instance = this;
    queueMicrotask(() => this.onopen?.());
  }
  send(data: unknown) {
    this.sent.push(data);
  }
  close() {
    this.readyState = 3;
    this.onclose?.();
  }
  emit(value: object) {
    this.onmessage?.({ data: JSON.stringify(value) });
  }
  raw(data: string | ArrayBuffer) {
    this.onmessage?.({ data });
  }
  json(i: number) {
    return JSON.parse(this.sent[i] as string);
  }
}

class Recorder {
  static isTypeSupported() {
    return true;
  }
  static instance: Recorder;
  static payload = ["answer"];
  state = "inactive";
  ondataavailable: ((event: { data: Blob }) => void) | null = null;
  onstop: (() => void) | null = null;
  onerror: (() => void) | null = null;
  constructor() {
    Recorder.instance = this;
  }
  start() {
    this.state = "recording";
  }
  stop() {
    this.state = "inactive";
    this.ondataavailable?.({ data: new Blob(Recorder.payload) });
    this.onstop?.();
  }
}

const track = { stop: vi.fn() };

beforeEach(() => {
  vi.clearAllMocks();
  mocks.replay.mockReturnValue(false);
  Recorder.payload = ["answer"];
  vi.stubGlobal("WebSocket", Socket);
  vi.stubGlobal("MediaRecorder", Recorder);
  Object.defineProperty(navigator, "mediaDevices", {
    configurable: true,
    value: { getUserMedia: vi.fn(async () => ({ getTracks: () => [track] })) },
  });
  Object.defineProperty(Blob.prototype, "arrayBuffer", {
    configurable: true,
    value: async () => new ArrayBuffer(8),
  });
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  Reflect.deleteProperty(Blob.prototype, "arrayBuffer");
});

async function connected() {
  const hook = renderHook(() =>
    useAudioStream({ interviewId: "id", enabled: true }),
  );
  await waitFor(() => expect(hook.result.current.connected).toBe(true));
  const socket = Socket.instance;
  act(() =>
    socket.emit({
      type: "STAGE_UPDATE",
      stage: "questioning",
      currentQuestion: 1,
      questionId: "q1",
    }),
  );
  return { ...hook, socket };
}

/** Reserve an attempt and start recording; returns the reserved answer id. */
async function startRecording(
  result: { current: ReturnType<typeof useAudioStream> },
  socket: Socket,
) {
  let started!: Promise<void>;
  act(() => {
    started = result.current.toggleRecording();
  });
  const answerId = socket.json(socket.sent.length - 1).answerId as string;
  await act(async () => {
    socket.emit({
      type: "STAGE_UPDATE",
      stage: "recording",
      questionId: "q1",
      answerId,
    });
    await started;
  });
  return answerId;
}

describe("incoming events", () => {
  it("shows a question with its audio, plays matching audio only and drops duplicates", async () => {
    const { result, socket, unmount } = await connected();
    const question = {
      type: "AI_TEXT",
      stage: "questioning",
      questionId: "q1",
      text: "Explain indexes",
      eventId: "e1",
    };
    act(() => socket.emit(question));
    act(() => socket.emit(question)); // same event id: ignored
    expect(result.current.waitingForQuestion).toBe(true);

    act(() =>
      socket.emit({
        type: "AI_AUDIO",
        questionId: "other",
        audioMimeType: "audio/mpeg",
      }),
    );
    act(() => socket.raw(new ArrayBuffer(4)));
    expect(mocks.play).not.toHaveBeenCalled(); // audio of another question

    act(() =>
      socket.emit({
        type: "AI_AUDIO",
        questionId: "q1",
        audioMimeType: "audio/mpeg",
      }),
    );
    act(() => socket.raw(new ArrayBuffer(4)));
    const [, mime, qid, onEnd, onStart] = mocks.play.mock.calls[0];
    expect([mime, qid]).toEqual(["audio/mpeg", "q1"]);
    act(() => onStart());
    act(() => onStart()); // showing the same question twice adds it once
    expect(result.current.questionPlaying).toBe(true);
    act(() => onEnd());
    expect(result.current.questionPlaying).toBe(false);
    expect(
      result.current.messages.filter((m) => m.type === "AI_TEXT"),
    ).toHaveLength(1);
    unmount();
  });

  it("falls back to text when no audio arrives", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const { result, socket, unmount } = await connected();
    act(() =>
      socket.emit({
        type: "AI_TEXT",
        stage: "questioning",
        questionId: "q1",
        text: "Q",
      }),
    );
    act(() => vi.advanceTimersByTime(QUESTION_TEXT_FALLBACK_MS));
    expect(result.current.messages.map((m) => m.text)).toEqual(["Q"]);
    unmount();
  });

  it("adds transcripts and non-question texts, ignoring repeated interviewer text", async () => {
    const { result, socket, unmount } = await connected();
    act(() =>
      socket.emit({ type: "TRANSCRIPTION", transcription: "My answer" }),
    );
    act(() =>
      socket.emit({
        type: "AI_TEXT",
        stage: "evaluating",
        questionId: "q1",
        text: "Thanks",
      }),
    );
    act(() =>
      socket.emit({
        type: "AI_TEXT",
        stage: "evaluating",
        questionId: "q1",
        text: "Thanks",
      }),
    );
    expect(
      result.current.messages.map((m) => m.transcription ?? m.text),
    ).toEqual(["My answer", "Thanks"]);
    unmount();
  });

  it("reports unreadable events, hints and errors", async () => {
    const { result, socket, unmount } = await connected();
    act(() => socket.raw("{not json"));
    expect(result.current.error).toMatch(/Could not read an interview event/);
    act(() =>
      socket.emit({
        type: "STAGE_UPDATE",
        stage: "questioning",
        questionId: "q1",
        reason: "not_heard",
      }),
    );
    expect(result.current.error).toBe(TURN_HINTS.not_heard);
    act(() => socket.emit({ type: "ERROR" }));
    expect(result.current.error).toBe("Processing failed");
    act(() => socket.onerror?.());
    expect(result.current.error).toMatch(/Connection failed/);
    unmount();
  });

  it("asks the server to repeat a question whose audio is gone", async () => {
    const { result, socket, unmount } = await connected();
    act(() =>
      socket.emit({
        type: "STAGE_UPDATE",
        stage: "questioning",
        questionId: "q1",
        reason: "repeat",
      }),
    );
    expect(socket.json(0)).toEqual({ type: "replay_audio", questionId: "q1" });
    act(() => result.current.replayAudio());
    expect(socket.json(1)).toEqual({ type: "replay_audio", questionId: "q1" });
    mocks.replay.mockReturnValue(true);
    act(() => result.current.replayAudio());
    expect(socket.sent).toHaveLength(2); // replayed locally
    unmount();
  });

  it("reports a failed ticket request", async () => {
    mocks.ticket.mockRejectedValueOnce("offline");
    const { result, unmount } = renderHook(() =>
      useAudioStream({ interviewId: "id", enabled: true }),
    );
    await waitFor(() =>
      expect(result.current.error).toMatch(/Connection failed/),
    );
    unmount();
  });
});

describe("recording", () => {
  it("refuses to record without an open connection", async () => {
    const { result, socket, unmount } = await connected();
    socket.readyState = 3;
    await act(async () => {
      await result.current.toggleRecording();
    });
    expect(result.current.error).toBe("Interview connection is not ready");
    unmount();
  });

  it("stops when the connection changes while the permission is checked", async () => {
    let answer!: (value: { state: string }) => void;
    Object.defineProperty(navigator, "permissions", {
      configurable: true,
      value: { query: () => new Promise((resolve) => (answer = resolve)) },
    });
    try {
      const { result, socket, unmount } = await connected();
      let started!: Promise<void>;
      act(() => {
        started = result.current.toggleRecording();
      });
      socket.readyState = 3;
      await act(async () => {
        answer({ state: "granted" });
        await started;
      });
      expect(result.current.error).toBe("Interview connection is not ready");
      expect(socket.sent).toHaveLength(0);
      unmount();
    } finally {
      Reflect.deleteProperty(navigator, "permissions");
    }
  });

  it("gives up the reservation after a timeout or a server error", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const { result, socket, unmount } = await connected();
    let started!: Promise<void>;
    act(() => {
      started = result.current.toggleRecording();
    });
    await act(async () => {
      vi.advanceTimersByTime(15000);
      await started;
    });
    expect(result.current.error).toMatch(/timed out/);
    expect(navigator.mediaDevices.getUserMedia).not.toHaveBeenCalled();
    unmount();

    vi.useRealTimers();
    const second = await connected();
    act(() => {
      started = second.result.current.toggleRecording();
    });
    await act(async () => {
      second.socket.emit({
        type: "ERROR",
        error: "Recording attempt is unavailable",
      });
      await started;
    });
    expect(second.result.current.processing).toBe(false);
    second.unmount();
  });

  it("releases the microphone when the connection closed while it was being opened", async () => {
    let grant!: (stream: unknown) => void;
    vi.mocked(navigator.mediaDevices.getUserMedia).mockImplementationOnce(
      () => new Promise((resolve) => (grant = resolve)),
    );
    const { result, socket, unmount } = await connected();
    let started!: Promise<void>;
    act(() => {
      started = result.current.toggleRecording();
    });
    const answerId = socket.json(0).answerId;
    await act(async () => {
      socket.emit({
        type: "STAGE_UPDATE",
        stage: "recording",
        questionId: "q1",
        answerId,
      });
    });
    await waitFor(() =>
      expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalled(),
    );
    socket.readyState = 3;
    await act(async () => {
      grant({ getTracks: () => [track] });
      await started;
    });
    expect(track.stop).toHaveBeenCalled();
    expect(result.current.recording).toBe(false);
    unmount();
  });

  it("skips an empty recording", async () => {
    Recorder.payload = [];
    const { result, socket, unmount } = await connected();
    const answerId = await startRecording(result, socket);
    await act(async () => {
      await result.current.toggleRecording();
    });
    expect(socket.json(socket.sent.length - 1)).toMatchObject({
      type: "skip_recording",
      answerId,
    });
    unmount();
  });

  it("skips when the recording cannot be read and reports a closed connection", async () => {
    Object.defineProperty(Blob.prototype, "arrayBuffer", {
      configurable: true,
      value: async () => {
        throw new Error("read failed");
      },
    });
    const first = await connected();
    const answerId = await startRecording(first.result, first.socket);
    await act(async () => {
      await first.result.current.toggleRecording();
    });
    await waitFor(() =>
      expect(first.socket.json(first.socket.sent.length - 1)).toMatchObject({
        type: "skip_recording",
        answerId,
      }),
    );
    first.unmount();

    Object.defineProperty(Blob.prototype, "arrayBuffer", {
      configurable: true,
      value: async () => new ArrayBuffer(8),
    });
    const second = await connected();
    await startRecording(second.result, second.socket);
    second.socket.readyState = 3;
    await act(async () => {
      Recorder.instance.stop();
    });
    await waitFor(() =>
      expect(second.result.current.error).toMatch(/Connection closed/),
    );
    second.unmount();
  });

  it("skips the answer when the recorder fails", async () => {
    const { result, socket, unmount } = await connected();
    const answerId = await startRecording(result, socket);
    act(() => Recorder.instance.onerror?.());
    expect(result.current.recording).toBe(false);
    expect(socket.json(socket.sent.length - 1)).toMatchObject({
      type: "skip_recording",
      answerId,
    });
    unmount();
  });

  it("reports a closed connection when a failed recording cannot be skipped", async () => {
    const { result, socket, unmount } = await connected();
    await startRecording(result, socket);
    socket.readyState = 3;
    act(() => Recorder.instance.onerror?.());
    expect(result.current.error).toMatch(/Connection closed/);
    unmount();
  });

  it("clears the pending answer once its transcript arrives and times out a slow evaluation", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const { result, socket, unmount } = await connected();
    const answerId = await startRecording(result, socket);
    await act(async () => {
      await result.current.toggleRecording();
    });
    await waitFor(() => expect(result.current.processing).toBe(true));
    act(() => vi.advanceTimersByTime(65000));
    expect(result.current.error).toMatch(/taking too long/);
    act(() =>
      socket.emit({ type: "TRANSCRIPTION", answerId, transcription: "done" }),
    );
    act(() =>
      socket.emit({
        type: "STAGE_UPDATE",
        stage: "questioning",
        currentQuestion: 2,
        questionId: "q1",
      }),
    );
    expect(result.current.canRecord).toBe(true);
    unmount();
  });

  it("cleans up the recorder and microphone when the connection drops mid-answer", async () => {
    const { result, socket, unmount } = await connected();
    await startRecording(result, socket);
    act(() => socket.close());
    expect(result.current.connected).toBe(false);
    expect(result.current.recording).toBe(false);
    expect(track.stop).toHaveBeenCalled();
    expect(mocks.stop).toHaveBeenCalled();
    unmount();
  });

  it("reconnects with a fresh ticket", async () => {
    const { result, unmount } = await connected();
    act(() => result.current.reconnect());
    await waitFor(() => expect(mocks.ticket).toHaveBeenCalledTimes(2));
    unmount();
  });
});
