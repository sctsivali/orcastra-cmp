"use client";

import { useEffect, useRef, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Loader2 } from "lucide-react";

import { Button } from "@/components/ui/button";
import { CodeBlock } from "@/components/ui/code-block";
import {
  Dialog,
  DialogBody,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { DialogSubmitError } from "@/components/ui/dialog-submit-error";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { useByteFormat } from "@/hooks/use-byte-format";
import { toast } from "@/hooks/use-toast";
import { credentialSourcesAPI } from "@/lib/credential-sources-api";
import {
  FORMAT_EXAMPLE,
  SOURCE_LIMITS,
  descriptionError,
  idError,
  keysError,
  labelError,
  parseKeys,
  pathError,
  suggestId,
} from "@/lib/credential-source-rules";
import { reconcileMutationImpact } from "@/lib/mutation-coherence";
import {
  CREDENTIAL_SOURCE_FORMATS,
  type CredentialSource,
  type CredentialSourceFormat,
} from "@/types/credential-sources";

interface CredentialSourceDialogProps {
  /** The source to edit, or null to add one. */
  source: CredentialSource | null;
  onOpenChange: (open: boolean) => void;
}

type Field = "label" | "id" | "path" | "keys" | "description";

function FieldError({ id, message }: { id: string; message: string | null }) {
  if (!message) return null;
  return (
    <p id={id} className="text-xs text-destructive">
      {message}
    </p>
  );
}

/**
 * Add or edit one allow-listed guest file. The id is what integrations send, so it is fixed once
 * saved; renaming it would break every caller, and the dialog says so.
 */
export function CredentialSourceDialog({ source, onOpenChange }: CredentialSourceDialogProps) {
  const queryClient = useQueryClient();
  const { formatBytes } = useByteFormat();
  const editing = source !== null;
  const [label, setLabel] = useState(source?.label ?? "");
  const [id, setId] = useState(source?.id ?? "");
  const [idTouched, setIdTouched] = useState(editing);
  const [format, setFormat] = useState<CredentialSourceFormat>(source?.format ?? "env");
  const [path, setPath] = useState(source?.path ?? "");
  const [keysText, setKeysText] = useState((source?.keys ?? []).join("\n"));
  const [description, setDescription] = useState(source?.description ?? "");
  const [enabled, setEnabled] = useState(source?.enabled ?? true);
  const [touched, setTouched] = useState<Set<Field>>(new Set());
  const [submitted, setSubmitted] = useState(false);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const formRef = useRef<HTMLFormElement>(null);

  // The id follows the label until the operator types one of their own.
  useEffect(() => {
    if (!idTouched) setId(suggestId(label));
  }, [label, idTouched]);

  const keys = parseKeys(keysText);
  const errors: Record<Field, string | null> = {
    label: labelError(label),
    id: editing ? null : idError(id),
    path: pathError(path),
    keys: keysError(format, keys),
    description: descriptionError(description),
  };
  const shown = (field: Field) => (submitted || touched.has(field) ? errors[field] : null);
  const touch = (field: Field) => setTouched((prev) => new Set(prev).add(field));
  const example = FORMAT_EXAMPLE[format];

  const mutation = useMutation({
    mutationFn: () => {
      const fields = {
        label: label.trim(),
        description: description.trim() || null,
        path,
        format,
        keys,
        enabled,
      };
      return source
        ? credentialSourcesAPI.update(source.id, fields)
        : credentialSourcesAPI.create({ id, ...fields });
    },
    onSuccess: (saved) => {
      void reconcileMutationImpact(queryClient, "credentialSource.write").catch(() => undefined);
      toast({
        title: editing ? "Source saved" : "Source added",
        description: saved.enabled
          ? `Integrations with instance.credentials can now read it as “${saved.id}”.`
          : `“${saved.id}” is off: integrations cannot read it until you turn it on.`,
      });
      onOpenChange(false);
    },
    onError: (error: Error) => setSubmitError(error.message),
  });

  const submit = (event: React.FormEvent) => {
    event.preventDefault();
    if (mutation.isPending) return;
    setSubmitted(true);
    setSubmitError(null);
    const first = (Object.keys(errors) as Field[]).find((field) => errors[field]);
    if (first) {
      // The first field that is wrong takes focus, so a keyboard user lands on what to fix.
      formRef.current?.querySelector<HTMLElement>(`[data-field="${first}"]`)?.focus();
      return;
    }
    mutation.mutate();
  };

  const describedBy = (field: Field, hint?: string) =>
    [hint, shown(field) ? `cs-${field}-error` : null].filter(Boolean).join(" ") || undefined;

  return (
    <Dialog open onOpenChange={onOpenChange}>
      <DialogContent className="max-w-xl max-h-[calc(100dvh-2rem)] flex flex-col overflow-hidden">
        <DialogHeader className="shrink-0">
          <DialogTitle>{editing ? "Edit Credential Source" : "Add Credential Source"}</DialogTitle>
          <DialogDescription>
            A file inside an instance where an app writes its generated credentials. Integrations
            name the source id; they never send a path, and they get only the keys listed here.
          </DialogDescription>
        </DialogHeader>
        <form ref={formRef} onSubmit={submit} noValidate className="flex min-h-0 flex-1 flex-col">
          <DialogBody className="-mr-2 pr-2">
            <div className="grid gap-4 py-4">
              <div className="space-y-2">
                <Label htmlFor="cs-label">Label</Label>
                <Input
                  id="cs-label"
                  name="label"
                  data-field="label"
                  autoComplete="off"
                  value={label}
                  maxLength={SOURCE_LIMITS.labelMax + 20}
                  placeholder="WordPress admin…"
                  onChange={(event) => setLabel(event.target.value)}
                  onBlur={() => touch("label")}
                  aria-invalid={!!shown("label")}
                  aria-describedby={describedBy("label")}
                />
                <FieldError id="cs-label-error" message={shown("label")} />
              </div>

              <div className="space-y-2">
                <Label htmlFor="cs-id">Source ID</Label>
                {source ? (
                  <>
                    <p id="cs-id" className="font-mono text-sm" translate="no">{source.id}</p>
                    <p className="text-xs text-muted-foreground">
                      Fixed once saved, because integrations call it by this id. To rename it, add a
                      new source and delete this one when no integration uses it.
                    </p>
                  </>
                ) : (
                  <>
                    <Input
                      id="cs-id"
                      name="source-id"
                      data-field="id"
                      className="font-mono"
                      autoComplete="off"
                      spellCheck={false}
                      autoCapitalize="none"
                      translate="no"
                      value={id}
                      maxLength={SOURCE_LIMITS.idMax + 20}
                      placeholder="wordpress-admin…"
                      onChange={(event) => {
                        setIdTouched(true);
                        setId(event.target.value);
                      }}
                      onBlur={() => touch("id")}
                      aria-invalid={!!shown("id")}
                      aria-describedby={describedBy("id", "cs-id-hint")}
                    />
                    <p id="cs-id-hint" className="text-xs text-muted-foreground">
                      What integrations send as <span className="font-mono">source_id</span>. It
                      cannot be changed later.
                    </p>
                    <FieldError id="cs-id-error" message={shown("id")} />
                  </>
                )}
              </div>

              <div className="grid gap-4 sm:grid-cols-[10rem_1fr]">
                <div className="space-y-2">
                  <Label htmlFor="cs-format">Format</Label>
                  <Select value={format} onValueChange={(value) => setFormat(value as CredentialSourceFormat)}>
                    <SelectTrigger id="cs-format">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      {CREDENTIAL_SOURCE_FORMATS.map((option) => (
                        <SelectItem key={option} value={option}>
                          {FORMAT_EXAMPLE[option].label}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </div>
                <div className="space-y-2 min-w-0">
                  <Label htmlFor="cs-path">Path in the instance</Label>
                  <Input
                    id="cs-path"
                    name="guest-path"
                    data-field="path"
                    className="font-mono"
                    autoComplete="off"
                    spellCheck={false}
                    autoCapitalize="none"
                    translate="no"
                    value={path}
                    placeholder={`${example.path}…`}
                    onChange={(event) => setPath(event.target.value)}
                    onBlur={() => touch("path")}
                    aria-invalid={!!shown("path")}
                    aria-describedby={describedBy("path", "cs-path-hint")}
                  />
                  <p id="cs-path-hint" className="text-xs text-muted-foreground">
                    One regular file. A link, a folder or a file over {formatBytes(SOURCE_LIMITS.fileBytes)} is
                    refused when read.
                  </p>
                  <FieldError id="cs-path-error" message={shown("path")} />
                </div>
              </div>

              <div className="space-y-2">
                <Label htmlFor="cs-keys">Keys to return</Label>
                <Textarea
                  id="cs-keys"
                  name="keys"
                  data-field="keys"
                  className="font-mono"
                  rows={4}
                  autoComplete="off"
                  spellCheck={false}
                  autoCapitalize="none"
                  translate="no"
                  value={keysText}
                  placeholder={`${example.keys.join("\n")}…`}
                  onChange={(event) => setKeysText(event.target.value)}
                  onBlur={() => touch("keys")}
                  aria-invalid={!!shown("keys")}
                  aria-describedby={describedBy("keys", "cs-keys-hint")}
                />
                <p id="cs-keys-hint" className="text-xs text-muted-foreground">
                  One per line, up to {SOURCE_LIMITS.keysMax}. Every other key in the file stays hidden.
                  {format === "json" && " Use dots for nested values, for example admin.password."}
                  {format === "ini" && " Use section.key for a key inside a [section]."}
                </p>
                <FieldError id="cs-keys-error" message={shown("keys")} />
              </div>

              <CodeBlock
                label={`Example ${example.label} file`}
                copyLabel="Example"
                value={example.file}
              />

              <div className="space-y-2">
                <Label htmlFor="cs-description">
                  Description <span className="font-normal text-muted-foreground">(optional)</span>
                </Label>
                <Textarea
                  id="cs-description"
                  name="description"
                  data-field="description"
                  rows={2}
                  autoComplete="off"
                  value={description}
                  placeholder="Which image writes this file, and when…"
                  onChange={(event) => setDescription(event.target.value)}
                  onBlur={() => touch("description")}
                  aria-invalid={!!shown("description")}
                  aria-describedby={describedBy("description")}
                />
                <FieldError id="cs-description-error" message={shown("description")} />
              </div>

              <div className="flex items-start justify-between gap-4 rounded-md border p-3">
                <div className="space-y-1">
                  <Label htmlFor="cs-enabled">Integrations can read it</Label>
                  <p id="cs-enabled-hint" className="text-xs text-muted-foreground">
                    Off keeps the source for testing; integrations calling it get 404 until it is on.
                  </p>
                </div>
                <Switch
                  id="cs-enabled"
                  checked={enabled}
                  onCheckedChange={setEnabled}
                  aria-describedby="cs-enabled-hint"
                />
              </div>
            </div>
          </DialogBody>
          <DialogSubmitError message={submitError} title={editing ? "Could not save the source" : "Could not add the source"} />
          <DialogFooter className="shrink-0 pt-4">
            <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
              Cancel
            </Button>
            <Button type="submit" disabled={mutation.isPending}>
              {mutation.isPending && <Loader2 className="mr-2 h-4 w-4 animate-spin" aria-hidden="true" />}
              {mutation.isPending ? "Saving…" : editing ? "Save Source" : "Add Source"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
