import { Slot } from "@radix-ui/react-slot";
import { cva, type VariantProps } from "class-variance-authority";
import { forwardRef, type ButtonHTMLAttributes } from "react";

import { cn } from "../../lib/utils";

export const buttonVariants = cva("ui-btn", {
  variants: {
    variant: {
      default: "ui-btn--default",
      primary: "ui-btn--primary",
      ghost: "ui-btn--ghost",
      danger: "ui-btn--danger",
    },
    size: {
      sm: "ui-btn--sm",
      md: "ui-btn--md",
      lg: "ui-btn--lg",
    },
  },
  defaultVariants: { variant: "default", size: "md" },
});

export interface ButtonProps
  extends ButtonHTMLAttributes<HTMLButtonElement>,
    VariantProps<typeof buttonVariants> {
  /** 渲染为子元素（Radix Slot），用于把链接伪装成按钮。 */
  asChild?: boolean;
}

export const Button = forwardRef<HTMLButtonElement, ButtonProps>(
  ({ className, variant, size, asChild = false, type, ...props }, ref) => {
    const Comp = asChild ? Slot : "button";
    return (
      <Comp
        ref={ref}
        {...(asChild ? {} : { type: type ?? "button" })}
        className={cn(buttonVariants({ variant, size }), className)}
        {...props}
      />
    );
  },
);
Button.displayName = "Button";
