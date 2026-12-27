import { Ban, Headphones, Undo2 } from "lucide-react";
import { Button } from "../ui/Button";

interface TakeoverBarProps {
  active: boolean;
  optedOut: boolean;
  pending: boolean;
  onToggle: (nextActive: boolean) => void;
}

export function TakeoverBar({ active, optedOut, pending, onToggle }: TakeoverBarProps) {
  if (optedOut) {
    return (
      <div className="inline-flex h-9 items-center gap-1.5 rounded-[6px] border border-danger-fg/25 bg-danger-bg px-3 text-[12px] font-medium text-danger-fg">
        <Ban className="size-3.5 shrink-0" aria-hidden="true" />
        Opted out (locked)
      </div>
    );
  }

  return (
    <Button
      variant={active ? "secondary" : "primary"}
      pending={pending}
      onClick={() => onToggle(!active)}
      className="min-w-[156px]"
    >
      {active ? (
        <>
          <Undo2 className="size-3.5 shrink-0" aria-hidden="true" />
          Return to agent
        </>
      ) : (
        <>
          <Headphones className="size-3.5 shrink-0" aria-hidden="true" />
          Take over chat
        </>
      )}
    </Button>
  );
}
