import type { LucideIcon } from "lucide-react";
import { Alert, AlertDescription } from "@/components/ui/alert";

interface Person {
  key: string;
  email: string;
  /** What to know about this person, continuing the line their address starts. */
  detail: string;
}

/** Something about people who lost access that is not finished, with the people it concerns. */
export function PeopleNotice({ icon: Icon, people, title, testId, children }: {
  icon: LucideIcon;
  people: Person[];
  title: string;
  testId: string;
  children: React.ReactNode;
}) {
  return (
    <Alert variant="warning" role="status" data-testid={testId}>
      <Icon className="h-4 w-4" aria-hidden="true" />
      <AlertDescription className="space-y-3">
        <div className="space-y-1">
          <p className="font-medium">{title}</p>
          <p className="text-muted-foreground">{children}</p>
        </div>
        {/* Bounded, so a long outage never pushes the user list off the screen. */}
        <ul className="max-h-48 space-y-1 overflow-y-auto" tabIndex={people.length > 2 ? 0 : undefined} aria-label={title}>
          {people.map((person) => (
            <li key={person.key} className="break-words">
              <span className="font-medium">{person.email}</span>
              <span className="text-muted-foreground"> {person.detail}</span>
            </li>
          ))}
        </ul>
      </AlertDescription>
    </Alert>
  );
}
