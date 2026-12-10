// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
  session: {
    data: { backendToken: "token", user: { id: "7" } },
    status: "authenticated",
  } as {
    data: { backendToken?: string; user?: { id?: string } } | null;
    status: string;
  },
  get: vi.fn(),
  put: vi.fn(),
  parseResume: vi.fn(),
  success: vi.fn(),
  error: vi.fn(),
}));
vi.mock("next-auth/react", () => ({ useSession: () => mocks.session }));
vi.mock("@/api/profile/profile.api", () => ({
  profileApi: {
    get: mocks.get,
    put: mocks.put,
    parseResume: mocks.parseResume,
  },
}));
vi.mock("sonner", () => ({
  toast: { success: mocks.success, error: mocks.error },
}));

import { ProfileForm } from "@/components/pages/profile/ProfileForm";
import { ProfileRequiredBanner } from "@/components/pages/profile/ProfileRequiredBanner";

const saved = {
  name: "Ada",
  surname: "Lovelace",
  phoneNumber: "+380671234567",
  linkedInUrl: "",
  githubUrl: "",
  yearsOfExperience: 3,
  techStack: ["Go", "React"],
  resume: "Old CV",
};

function renderWithClient(ui: ReactNode) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>{ui}</QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  mocks.session = {
    data: { backendToken: "token", user: { id: "7" } },
    status: "authenticated",
  };
});
afterEach(cleanup);

describe("ProfileForm", () => {
  it("asks an anonymous visitor to sign in", () => {
    mocks.session = { data: null, status: "unauthenticated" };
    renderWithClient(<ProfileForm />);
    expect(
      screen.getByText("Sign in to edit your candidate profile."),
    ).toBeTruthy();
  });

  it("shows a skeleton while loading and a retry on failure", async () => {
    mocks.session = { data: null, status: "loading" };
    const { unmount } = renderWithClient(<ProfileForm />);
    expect(screen.getByLabelText("Loading profile")).toBeTruthy();
    unmount();

    mocks.session = {
      data: { backendToken: "token", user: { id: "7" } },
      status: "authenticated",
    };
    mocks.get.mockRejectedValueOnce(new Error("down"));
    renderWithClient(<ProfileForm />);
    expect(
      await screen.findByText("Could not load your profile."),
    ).toBeTruthy();
    mocks.get.mockResolvedValueOnce(saved);
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByDisplayValue("Ada")).toBeTruthy();
  });

  it("edits and saves the profile with split skills", async () => {
    mocks.get.mockResolvedValue(saved);
    mocks.put.mockImplementation(async (value) => value);
    renderWithClient(<ProfileForm />);
    expect(await screen.findByText("All changes saved")).toBeTruthy();
    expect(
      screen.getByRole("link", { name: /Choose an interview/ }),
    ).toBeTruthy();

    fireEvent.change(screen.getByDisplayValue("Ada"), {
      target: { value: "Augusta" },
    });
    fireEvent.change(screen.getByDisplayValue("Go, React"), {
      target: { value: "Go, , SQL " },
    });
    fireEvent.change(screen.getByDisplayValue("3"), { target: { value: "" } });
    expect(screen.getByText("Unsaved changes")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Save profile" }));
    await waitFor(() =>
      expect(mocks.success).toHaveBeenCalledWith("Profile saved"),
    );
    expect(mocks.put).toHaveBeenCalledWith(
      expect.objectContaining({
        name: "Augusta",
        techStack: ["Go", "SQL"],
        yearsOfExperience: 0,
      }),
      "token",
    );
  });

  it("reports a save error", async () => {
    mocks.get.mockResolvedValue(null);
    mocks.put.mockRejectedValue(new Error("name is required"));
    renderWithClient(<ProfileForm />);
    const name = await screen.findByLabelText(/First name/);
    fireEvent.change(name, { target: { value: "Ada" } });
    fireEvent.submit(name.closest("form")!);
    await waitFor(() =>
      expect(mocks.error).toHaveBeenCalledWith("name is required"),
    );
  });

  it("fills the resume text from an uploaded file and offers undo", async () => {
    mocks.get.mockResolvedValue(saved);
    let finish: (text: string) => void = () => {};
    mocks.parseResume.mockImplementation((_file, _token, onProgress) => {
      onProgress(40);
      return new Promise((resolve) => (finish = resolve));
    });
    const { container } = renderWithClient(<ProfileForm />);
    await screen.findByDisplayValue("Old CV");
    const input = container.querySelector(
      'input[type="file"]',
    ) as HTMLInputElement;
    fireEvent.change(input, {
      target: { files: [new File(["%PDF"], "cv.pdf")] },
    });
    expect(await screen.findByText("Uploading resume… 40%")).toBeTruthy();
    await act(async () => finish("New CV"));
    expect(await screen.findByDisplayValue("New CV")).toBeTruthy();
    expect(screen.getByText("cv.pdf")).toBeTruthy();
    const undo = mocks.success.mock.calls[0][1].action;
    act(() => undo.onClick());
    expect(await screen.findByDisplayValue("Old CV")).toBeTruthy();
  });

  it("reports an unreadable dropped file", async () => {
    mocks.get.mockResolvedValue(saved);
    mocks.parseResume.mockRejectedValue(
      new Error("Choose a PDF or DOCX file."),
    );
    renderWithClient(<ProfileForm />);
    const zone = (await screen.findByText(/Drop your CV here/)).closest(
      "label",
    )!;
    fireEvent.dragOver(zone);
    fireEvent.drop(zone, {
      dataTransfer: { files: [new File(["x"], "cv.txt")] },
    });
    await waitFor(() =>
      expect(mocks.error).toHaveBeenCalledWith("Choose a PDF or DOCX file."),
    );
  });
});

describe("ProfileRequiredBanner", () => {
  it("appears only when the profile is missing", async () => {
    mocks.get.mockResolvedValue(null);
    renderWithClient(<ProfileRequiredBanner />);
    expect(
      await screen.findByText("Complete your profile first."),
    ).toBeTruthy();
    cleanup();
    mocks.get.mockResolvedValue(saved);
    renderWithClient(<ProfileRequiredBanner />);
    await waitFor(() => expect(mocks.get).toHaveBeenCalledTimes(2));
    expect(screen.queryByText("Complete your profile first.")).toBeNull();
  });
});

describe("ProfileForm first resume", () => {
  it("offers no undo when there was no resume text before", async () => {
    mocks.get.mockResolvedValue({ ...saved, resume: "" });
    mocks.parseResume.mockResolvedValue("Fresh CV");
    const { container } = renderWithClient(<ProfileForm />);
    await screen.findByDisplayValue("Ada");
    const input = container.querySelector(
      'input[type="file"]',
    ) as HTMLInputElement;
    fireEvent.change(input, {
      target: { files: [new File(["%PDF"], "cv.pdf")] },
    });
    expect(await screen.findByDisplayValue("Fresh CV")).toBeTruthy();
    expect(mocks.success.mock.calls.at(-1)[1].action).toBeUndefined();
  });
});

describe("ProfileForm unsaved changes", () => {
  it("warns before leaving with unsaved edits and shows text extraction progress", async () => {
    mocks.get.mockResolvedValue(saved);
    mocks.parseResume.mockImplementation((_file, _token, onProgress) => {
      onProgress(null);
      return new Promise(() => {});
    });
    const { container } = renderWithClient(<ProfileForm />);
    fireEvent.change(await screen.findByDisplayValue("Ada"), {
      target: { value: "Augusta" },
    });
    const event = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(event);
    expect(event.defaultPrevented).toBe(true);

    const input = container.querySelector(
      'input[type="file"]',
    ) as HTMLInputElement;
    fireEvent.change(input, {
      target: { files: [new File(["%PDF"], "cv.pdf")] },
    });
    expect(
      await screen.findByText("Extracting text from your resume…"),
    ).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /Cancel/ }));
  });
});
