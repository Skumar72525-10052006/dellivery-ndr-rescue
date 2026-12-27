import { type ButtonHTMLAttributes, forwardRef } from "react";
import { cva, type VariantProps } from "class-variance-authority";
import { Loader2 } from "lucide-react";
import { cn } from "../../lib/utils";

const buttonVariants = cva(
  "btn-press inline-flex items-center justify-center gap-1.5 whitespace-nowrap rounded-[6px] text-[13px] font-medium select-none disabled:opacity-50 aria-disabled:opacity-70 aria-disabled:cursor-not-allowed",
  {
    variants: {
      variant: {
        primary: "bg-accent text-panel hover:bg-accent-hover border border-transparent",
        secondary:
          "bg-panel text-ink border border-border-control hover:bg-hover",
        ghost: "bg-transparent text-ink-secondary hover:bg-hover hover:text-ink border border-transparent",
        danger: "bg-danger-bg text-danger-fg border border-danger-fg/25 hover:bg-danger-bg/80",
      },
      size: {
        sm: "h-8 px-2.5 text-[12px]",
        md: "h-9 px-3.5",
        lg: "h-11 px-4 text-[14px]",
      },
    },
    defaultVariants: {
      variant: "secondary",
      size: "md",
    },
  },
);

export interface ButtonProps
  extends ButtonHTMLAttributes<HTMLButtonElement>,
    VariantProps<typeof buttonVariants> {
  pending?: boolean;
}

/** Accessible shadcn-style Button preserving focus during pending state. */
export const Button = forwardRef<HTMLButtonElement, ButtonProps>(
  ({ className, variant, size, type = "button", pending = false, children, onClick, ...props }, ref) => {
    return (
      <button
        ref={ref}
        type={type}
        aria-disabled={pending || props.disabled ? "true" : undefined}
        aria-busy={pending ? "true" : undefined}
        className={cn(buttonVariants({ variant, size }), className)}
        onClick={(e) => {
          if (pending || props.disabled) {
            e.preventDefault();
            return;
          }
          onClick?.(e);
        }}
        {...props}
      >
        {pending ? <Loader2 className="size-3.5 animate-spin shrink-0" aria-hidden="true" /> : null}
        {children}
      </button>
    );
  },
);
Button.displayName = "Button";
