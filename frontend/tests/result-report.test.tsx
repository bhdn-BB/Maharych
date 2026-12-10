// @vitest-environment jsdom
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import InterviewResultPage from "@/app/interview/[id]/result/page";

const mocks = vi.hoisted(() => ({
  interview: vi.fn(),
  feedback: vi.fn(),
  getReportPDF: vi.fn(),
}));

vi.mock("next/navigation", () => ({ useParams: () => ({ id: "iv-1" }) }));
vi.mock("@/hooks/use-backend-token", () => ({
  useBackendToken: () => "token",
}));
vi.mock("@/api/interviews/interviews.api", () => ({
  interviewsApi: { getReportPDF: mocks.getReportPDF },
}));
vi.mock("@/hooks/use-interview", () => ({
  useInterview: () => mocks.interview(),
  useInterviewFeedback: () => mocks.feedback(),
}));

const report = {
  overall_score: 82,
  score_scale: 100,
  recommendation: "consider",
  summary: "Solid fundamentals.",
  top_strengths: ["Clear structure"],
  top_weaknesses: ["Edge cases"],
  partial: true,
  questions: [
    {
      question_id: "q1",
      topic_index: 1,
      question: "Explain indexes",
      answer: "B-trees",
      comment: "Good",
      clarification: false,
      skipped: false,
    },
    {
      question_id: "q2",
      topic_index: 1,
      question: "And hash indexes?",
      answer: "",
      comment: "",
      clarification: true,
      skipped: true,
    },
  ],
  topic_scores: [
    {
      topic_index: 1,
      question_type: "algorithms",
      score: 120,
      comment: "Above the scale is clamped",
    },
  ],
};

beforeEach(() => {
  vi.clearAllMocks();
  mocks.interview.mockReturnValue({
    isLoading: false,
    isError: false,
    data: {
      id: "iv-1",
      status: "completed",
      position: "backend",
      level: "middle",
    },
  });
  mocks.feedback.mockReturnValue({
    isLoading: false,
    isError: false,
    data: report,
  });
});
afterEach(cleanup);

it("shows a loader and a not-found state", () => {
  mocks.interview.mockReturnValueOnce({ isLoading: true });
  const { container, unmount } = render(<InterviewResultPage />);
  expect(container.querySelector(".animate-spin")).toBeTruthy();
  unmount();
  mocks.interview.mockReturnValueOnce({
    isLoading: false,
    isError: true,
    data: undefined,
  });
  render(<InterviewResultPage />);
  expect(screen.getByText("Interview not found.")).toBeTruthy();
});

it("renders the full report with scores, answers and follow-ups", () => {
  render(<InterviewResultPage />);
  expect(screen.getByText("82/100")).toBeTruthy();
  expect(screen.getByText("Clear structure")).toBeTruthy();
  expect(screen.getByText("Edge cases")).toBeTruthy();
  expect(screen.getByText(/Partial interview/)).toBeTruthy();
  expect(screen.getByText("1. And hash indexes? (follow-up)")).toBeTruthy();
  expect(screen.getByText("No answer — question skipped.")).toBeTruthy();
  const meter = screen.getByRole("meter", { name: "Question 1 score" });
  expect((meter.firstChild as HTMLElement).style.width).toBe("100%");
});

it("explains a missing assessment and a report load error", () => {
  mocks.feedback.mockReturnValueOnce({
    isLoading: false,
    isError: false,
    data: null,
  });
  const { unmount } = render(<InterviewResultPage />);
  expect(screen.getByText(/ended before a final assessment/)).toBeTruthy();
  expect(screen.queryByRole("button", { name: /Download PDF/ })).toBeNull();
  unmount();
  mocks.feedback.mockReturnValueOnce({
    isLoading: false,
    isError: true,
    data: report,
  });
  render(<InterviewResultPage />);
  expect(screen.getByRole("alert").textContent).toMatch(/could not be loaded/);
});

it("downloads the PDF, waits while it is prepared and reports errors", async () => {
  URL.createObjectURL = vi.fn(() => "blob:report");
  URL.revokeObjectURL = vi.fn();
  const click = vi
    .spyOn(HTMLAnchorElement.prototype, "click")
    .mockImplementation(() => {});
  render(<InterviewResultPage />);
  const button = screen.getByRole("button", { name: /Download PDF report/ });

  mocks.getReportPDF.mockResolvedValueOnce(new Blob(["%PDF"]));
  fireEvent.click(button);
  await waitFor(() => expect(click).toHaveBeenCalled());
  expect(mocks.getReportPDF).toHaveBeenCalledWith("iv-1", "token");

  mocks.getReportPDF.mockResolvedValueOnce(null);
  fireEvent.click(button);
  expect(await screen.findByText(/still being prepared/)).toBeTruthy();

  mocks.getReportPDF.mockRejectedValueOnce(new Error("network"));
  fireEvent.click(button);
  expect((await screen.findByRole("alert")).textContent).toMatch(
    /could not be downloaded/,
  );
  click.mockRestore();
});
