import { Link } from "react-router";
import { Button } from "@/components/ui/Button";
import { EmptyState } from "@/components/ui/States";

export default function NotFound() {
  return (
    <EmptyState
      className="py-24"
      title="Page not found"
      description="That address doesn't match any page in the studio."
      action={
        <Link to="/">
          <Button variant="primary">Go to Overview</Button>
        </Link>
      }
    />
  );
}
