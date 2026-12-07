/** Cancels superseded requests and guards even responses that ignore cancellation. */
export class LatestRequest {
  private controller: AbortController | null = null;
  private generation = 0;
  invalidate() {
    this.generation += 1;
    this.controller?.abort();
    this.controller = null;
  }
  begin() {
    this.invalidate();
    const generation = this.generation;
    const controller = new AbortController();
    this.controller = controller;
    return {
      signal: controller.signal,
      isCurrent: () => generation === this.generation && !controller.signal.aborted,
    };
  }
}
