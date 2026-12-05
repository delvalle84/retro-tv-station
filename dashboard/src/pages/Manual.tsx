import { api, type Entry } from "../api";
import { useStation } from "../station";

/** Under a program someone put on by hand (or the AI director picked): a way back to what was scheduled. */
export function BackToSchedule({ entry, className }: { entry: Entry; className?: string }) {
  const { act } = useStation();
  if (!entry.locked || entry.source === "generator") return null;
  const who = entry.source === "director" ? "The AI director put this on." : "Put on by hand.";
  return (
    <p className={className}>
      <span>{who}</span>
      <button type="button" onClick={() => {
        if (confirm(`Stop "${entry.series_title ?? entry.title}" and go back to what was scheduled?`)) {
          act("Back to the schedule", () => api.removeEntry(entry.id));
        }
      }}>Back to the schedule</button>
    </p>
  );
}
