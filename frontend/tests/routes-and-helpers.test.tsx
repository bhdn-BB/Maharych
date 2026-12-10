// @vitest-environment jsdom
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({ getAll: vi.fn() }));
vi.mock("@/api/interview-options/interview-options.api", () => ({
  interviewOptionsApi: { getAll: mocks.getAll },
}));
vi.mock("@/components/pages/interview/InterviewPage", () => ({
  InterviewPage: () => <p>interview page</p>,
}));
vi.mock("@/components/pages/home/HomePage", () => ({
  HomePage: () => <p>home page</p>,
}));
vi.mock("@/components/providers", () => ({
  Providers: ({ children }: { children: React.ReactNode }) => children,
}));

import HomeRoute from "@/app/(main)/page";
import InterviewRoute from "@/app/interview/[id]/page";
import RootLayout, { metadata } from "@/app/layout";
import { interviewOptionQueries } from "@/api/interview-options/interview-options.queries";
import { fadeUp as dashboardFadeUp } from "@/components/pages/dashboard/utils/animations";
import { fadeUp as homeFadeUp } from "@/components/pages/home/utils/animations";
import { Logo } from "@/components/assets/Logo";

afterEach(cleanup);

it("renders the home and interview routes", () => {
  render(<HomeRoute />);
  expect(screen.getByText("home page")).toBeTruthy();
  cleanup();
  render(<InterviewRoute />);
  expect(screen.getByText("interview page")).toBeTruthy();
});

it("wraps every page in the providers inside an English document", () => {
  const page = RootLayout({ children: <p>child</p> });
  expect(page.type).toBe("html");
  expect(page.props.lang).toBe("en");
  expect(metadata.title).toBe("InterviewLeap");
});

it("caches interview options for an hour", async () => {
  mocks.getAll.mockResolvedValue({ levels: [] });
  const query = interviewOptionQueries.all();
  expect(query.queryKey).toEqual(["interview-options"]);
  expect(query.staleTime).toBe(3600 * 1000);
  expect(await query.queryFn()).toEqual({ levels: [] });
});

it("staggers fade-in animations by position", () => {
  for (const fadeUp of [dashboardFadeUp, homeFadeUp]) {
    expect(fadeUp.visible(3).transition.delay).toBeCloseTo(0.3);
  }
});

it("renders the logo with and without a link", () => {
  const { container } = render(<Logo variant="full" className="x" />);
  expect(container.querySelector("a")).toBeNull();
  cleanup();
  const linked = render(<Logo variant="full" href="/" />);
  expect(linked.container.querySelector("a")?.getAttribute("href")).toBe("/");
});

it("shows a spinner on the start button while the interview starts", async () => {
  const { SelectionBar } =
    await import("@/components/pages/dashboard/components/SelectionBar");
  const { container } = render(
    <SelectionBar
      level="junior"
      position="Backend"
      focus="Algorithms"
      language="uk"
      voice="Anna"
      onStart={() => {}}
      isPending
      allSelected
      visible
    />,
  );
  expect(container.querySelector(".animate-spin")).toBeTruthy();
});
