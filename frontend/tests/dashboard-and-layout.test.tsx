// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
  session: { data: { backendToken: "token", user: { id: "7" } } } as {
    data: unknown;
  },
  list: vi.fn(),
  remove: vi.fn(),
  profileGet: vi.fn(),
  getAll: vi.fn(),
  signOut: vi.fn(),
  redirect: vi.fn(),
}));
vi.mock("next-auth/react", () => ({
  useSession: () => mocks.session,
  signOut: mocks.signOut,
  SessionProvider: ({ children }: { children: ReactNode }) => children,
}));
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn() }),
  useParams: () => ({ id: "i-1" }),
  redirect: mocks.redirect,
}));
vi.mock("@/api/interviews/interviews.api", () => ({
  interviewsApi: { list: mocks.list, remove: mocks.remove, start: vi.fn() },
}));
vi.mock("@/api/profile/profile.api", () => ({
  profileApi: { get: mocks.profileGet },
}));
vi.mock("@/api/interview-options/interview-options.api", () => ({
  interviewOptionsApi: { getAll: mocks.getAll },
}));
vi.mock("@/lib/fetch", () => ({
  apiFetch: vi.fn(),
  BACKEND_URL: "http://api",
}));

import MainLayout from "@/app/(main)/layout";
import AuthLayout from "@/app/(auth)/layout";
import LoginPage from "@/app/(auth)/login/page";
import RegisterPage from "@/app/(auth)/register/page";
import DashboardRoute from "@/app/(main)/dashboard/page";
import PrivacyPage from "@/app/(main)/privacy/page";
import TermsPage from "@/app/(main)/terms/page";
import ProfilePage from "@/app/(main)/profile/page";
import SetupRoute from "@/app/(main)/setup/page";
import InterviewIndexPage from "@/app/interview/page";
import NotFound from "@/app/not-found";
import { DashboardPage } from "@/components/pages/dashboard/DashboardPage";
import { RecentInterviews } from "@/components/pages/dashboard/components/RecentInterviews";
import { Providers } from "@/components/providers";

const options = {
  levels: [
    {
      id: 1,
      category: "level",
      key: "junior",
      label: "Junior",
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
  ],
};

const interview = (id: string, status: string) => ({
  id,
  status,
  level: "middle",
  position: "backend",
  startedAt: "2026-11-01T10:00:00Z",
});

function withClient(ui: ReactNode) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>{ui}</QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  mocks.session = { data: { backendToken: "token", user: { id: "7" } } };
  mocks.profileGet.mockResolvedValue({
    name: "Ada",
    surname: "Lovelace",
    phoneNumber: "+380671234567",
    linkedInUrl: "",
    githubUrl: "",
    yearsOfExperience: 3,
    techStack: ["Go"],
    resume: "",
  });
  mocks.getAll.mockResolvedValue(options);
  mocks.list.mockResolvedValue({ items: [], total: 0, page: 1, pageSize: 10 });
});
afterEach(cleanup);

describe("RecentInterviews", () => {
  it("shows loading, empty and error states", async () => {
    withClient(<RecentInterviews />);
    expect(screen.getByText("Loading interview history…")).toBeTruthy();
    expect(await screen.findByText("No interviews yet.")).toBeTruthy();
    cleanup();
    mocks.list.mockRejectedValue(new Error("down"));
    withClient(<RecentInterviews />);
    expect(
      await screen.findByText("Interview history is unavailable."),
    ).toBeTruthy();
  });

  it("links each interview to its next action and pages through history", async () => {
    mocks.list.mockImplementation(async (_token: string, page: number) => ({
      items:
        page === 1
          ? [
              interview("a", "completed"),
              interview("b", "in_progress"),
              interview("c", "abandoned"),
              interview("d", "finalizing"),
            ]
          : [interview("e", "custom_state")],
      total: 11,
      page,
      pageSize: 10,
    }));
    withClient(<RecentInterviews />);
    expect(
      (
        await screen.findByRole("link", { name: /View report & PDF/ })
      ).getAttribute("href"),
    ).toBe("/interview/a/result");
    expect(
      screen
        .getByRole("link", { name: /Continue interview/ })
        .getAttribute("href"),
    ).toBe("/interview/b");
    expect(
      screen.getByText(/No report — no answer was evaluated/),
    ).toBeTruthy();
    const deleteButtons = screen.getAllByRole("button", {
      name: "Delete interview",
    }) as HTMLButtonElement[];
    expect(deleteButtons[3].disabled).toBe(true); // finalizing cannot be deleted

    fireEvent.click(screen.getByRole("button", { name: "Next" }));
    expect(await screen.findByText(/custom state/)).toBeTruthy();
    expect(screen.getByText("Page 2")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Previous" }));
    expect(await screen.findByText("Page 1")).toBeTruthy();
  });

  it("deletes after confirmation and reports a failure", async () => {
    mocks.list.mockResolvedValue({
      items: [interview("a", "completed")],
      total: 1,
      page: 1,
      pageSize: 10,
    });
    mocks.remove.mockRejectedValueOnce(
      new Error("Could not delete the interview"),
    );
    withClient(<RecentInterviews />);
    fireEvent.click(
      await screen.findByRole("button", { name: "Delete interview" }),
    );
    fireEvent.click(await screen.findByRole("button", { name: "Delete" }));
    expect((await screen.findByRole("alert")).textContent).toBe(
      "Could not delete the interview",
    );

    mocks.remove.mockResolvedValueOnce(undefined);
    fireEvent.click(screen.getByRole("button", { name: "Delete interview" }));
    fireEvent.click(await screen.findByRole("button", { name: "Delete" }));
    await waitFor(() => expect(mocks.remove).toHaveBeenCalledTimes(2));
  });
});

describe("DashboardPage", () => {
  it("renders option sections, the voice choice and history", async () => {
    withClient(<DashboardPage options={options as never} />);
    expect(screen.getByRole("button", { name: /Junior/ })).toBeTruthy();
    expect(screen.getByText("Interviewer voice")).toBeTruthy();
    // FR-18: the candidate is told before starting that audio goes to an external AI provider.
    expect(
      screen.getByText(/recordings are sent to an external AI provider/),
    ).toBeTruthy();
    expect(
      screen.getByText(/questions, transcripts and results are saved/),
    ).toBeTruthy();
    expect(await screen.findByText("No interviews yet.")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /Junior/ }));
  });

  it("explains when no interview options are available", () => {
    withClient(
      <DashboardPage options={{ levels: [], positions: [], focuses: [] }} />,
    );
    expect(screen.getByText("Interview options are unavailable")).toBeTruthy();
  });
});

describe("layout and routes", () => {
  it("shows sign-in for visitors and account actions for candidates", () => {
    mocks.session = { data: null };
    render(
      <MainLayout>
        <p>content</p>
      </MainLayout>,
    );
    expect(
      screen.getByRole("link", { name: "Sign In" }).getAttribute("href"),
    ).toBe("/login");
    expect(screen.getByRole("link", { name: "Privacy Policy" })).toBeTruthy();
    cleanup();

    mocks.session = { data: { user: { id: "7" } } };
    render(
      <MainLayout>
        <p>content</p>
      </MainLayout>,
    );
    expect(
      screen.getByRole("link", { name: /My interviews/ }).getAttribute("href"),
    ).toBe("/dashboard");
    fireEvent.click(screen.getByRole("button", { name: "Sign out" }));
    expect(mocks.signOut).toHaveBeenCalledWith({ callbackUrl: "/" });
  });

  it("renders auth pages, static pages and server routes", async () => {
    withClient(
      <AuthLayout>
        <LoginPage />
      </AuthLayout>,
    );
    expect(screen.getByText("Welcome back")).toBeTruthy();
    cleanup();
    withClient(<RegisterPage />);
    expect(screen.getByText("Create your account")).toBeTruthy();
    cleanup();

    render(<PrivacyPage />);
    expect(screen.getAllByText(/Privacy/).length).toBeGreaterThan(0);
    cleanup();
    render(<TermsPage />);
    expect(screen.getAllByText(/Terms/).length).toBeGreaterThan(0);
    cleanup();
    render(<NotFound />);
    expect(screen.getByText("404")).toBeTruthy();
    cleanup();

    withClient(await DashboardRoute());
    expect(screen.getByRole("button", { name: /Junior/ })).toBeTruthy();
    cleanup();
    withClient(await SetupRoute());
    expect(
      screen.getByRole("heading", { name: "Experience Level" }),
    ).toBeTruthy();
    cleanup();
    withClient(<ProfilePage />);
    expect(screen.getByRole("heading", { name: "Profile" })).toBeTruthy();
    expect(await screen.findByDisplayValue("Ada")).toBeTruthy();

    InterviewIndexPage();
    expect(mocks.redirect).toHaveBeenCalledWith("/setup");
  });

  it("provides session, query and toast context", () => {
    window.matchMedia ??= vi.fn().mockReturnValue({
      matches: false,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      addListener: vi.fn(),
      removeListener: vi.fn(),
    });
    render(
      <Providers>
        <p>inside</p>
      </Providers>,
    );
    expect(screen.getByText("inside")).toBeTruthy();
  });
});
