// @vitest-environment jsdom
import { act, renderHook } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { reducer, toast, useToast } from "@/hooks/use-toast";

afterEach(() => vi.useRealTimers());

describe("toast reducer", () => {
  const item = (id: string) => ({ id, title: id, open: true });

  it("keeps only the newest toast and updates, dismisses and removes it", () => {
    let state = reducer(
      { toasts: [] },
      { type: "ADD_TOAST", toast: item("1") },
    );
    state = reducer(state, { type: "ADD_TOAST", toast: item("2") });
    expect(state.toasts.map((t) => t.id)).toEqual(["2"]);

    state = reducer(state, {
      type: "UPDATE_TOAST",
      toast: { id: "2", title: "changed" },
    });
    expect(state.toasts[0].title).toBe("changed");

    state = reducer(state, { type: "DISMISS_TOAST", toastId: "2" });
    expect(state.toasts[0].open).toBe(false);
    const pair = reducer(
      { toasts: [item("a"), item("b")] },
      { type: "DISMISS_TOAST", toastId: "a" },
    );
    expect(pair.toasts.map((t) => t.open)).toEqual([false, true]);
    state = reducer({ toasts: [item("3")] }, { type: "DISMISS_TOAST" });
    expect(state.toasts[0].open).toBe(false);

    expect(
      reducer({ toasts: [item("4")] }, { type: "REMOVE_TOAST", toastId: "4" })
        .toasts,
    ).toEqual([]);
    expect(
      reducer({ toasts: [item("5")] }, { type: "REMOVE_TOAST" }).toasts,
    ).toEqual([]);
  });
});

describe("useToast", () => {
  it("shows, updates and dismisses toasts through the shared store", () => {
    vi.useFakeTimers();
    const { result } = renderHook(() => useToast());
    let handle: ReturnType<typeof toast>;
    act(() => {
      handle = toast({ title: "Saved" });
    });
    expect(result.current.toasts[0].title).toBe("Saved");

    act(() => handle.update({ id: handle.id, title: "Saved again" }));
    expect(result.current.toasts[0].title).toBe("Saved again");

    act(() => result.current.toasts[0].onOpenChange?.(false));
    expect(result.current.toasts[0].open).toBe(false);

    act(() => result.current.dismiss());
    act(() => vi.runAllTimers());
    expect(result.current.toasts).toEqual([]);
  });
});
