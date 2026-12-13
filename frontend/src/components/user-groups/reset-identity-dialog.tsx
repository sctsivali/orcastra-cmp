"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Loader2 } from "lucide-react";
import {
  AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent, AlertDialogDescription,
  AlertDialogFooter, AlertDialogHeader, AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { toast } from "@/hooks/use-toast";
import { api } from "@/lib/api";
import { reconcileMutationImpact } from "@/lib/mutation-coherence";

interface ResetIdentityDialogProps {
  /** The address to reset; null keeps the dialog closed. */
  email: string | null;
  onClose: () => void;
}

/**
 * An Administrator lets an address bind to a new identity-provider account at its next sign-in.
 *
 * The backend refuses a token whose email is bound to another account (services/identity_binding.py).
 * This is the way past it when the account was legitimately recreated; organizations and roles stay.
 */
export function ResetIdentityDialog({ email, onClose }: ResetIdentityDialogProps) {
  const queryClient = useQueryClient();
  const reset = useMutation({
    mutationFn: (address: string) => api.userGroups.resetIdentity(address),
    onSuccess: (result) => {
      void reconcileMutationImpact(queryClient, "user-group.write").catch(() => undefined);
      toast({
        title: "Sign-in identity reset",
        description:
          result.removed > 0
            ? `The next sign-in of ${result.user_email} binds to the account it uses then.`
            : `${result.user_email} had no sign-in identity bound yet. Nothing changed.`,
      });
      onClose();
    },
    onError: (error: Error) => {
      toast({ title: "Could not reset the sign-in identity", description: error.message, variant: "destructive" });
    },
  });

  return (
    <AlertDialog open={email !== null} onOpenChange={(open) => !open && !reset.isPending && onClose()}>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>Reset Sign-in Identity</AlertDialogTitle>
          <AlertDialogDescription>
            <strong className="break-all">{email}</strong> is bound to the identity provider account it
            first signed in with. After a reset, the next account that signs in with this address is
            bound instead. Use this when the person&apos;s account was recreated. Organizations and
            roles stay as they are.
          </AlertDialogDescription>
        </AlertDialogHeader>
        <AlertDialogFooter>
          <AlertDialogCancel disabled={reset.isPending}>Cancel</AlertDialogCancel>
          <AlertDialogAction
            disabled={reset.isPending || email === null}
            onClick={(event) => {
              // Stay open until the server answers, so a failure is not hidden by the close.
              event.preventDefault();
              if (email) reset.mutate(email);
            }}
          >
            {reset.isPending ? <Loader2 className="mr-2 h-4 w-4 animate-spin" aria-hidden="true" /> : null}
            Reset identity
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}
