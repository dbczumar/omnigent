// Whether a task's prompt can be answered in place, with plain Approve and Reject, and the
// verdict's metadata for a native harness. A question, plan, form, option list or external page
// needs its own card's controls, so the row sends the person there instead.

import { askUserQuestionPayloadOf, exitPlanModePlan } from "@/lib/askUserQuestion";
import type { ElicitationRequest } from "@/lib/events";
import type { NativePermissionDelivery } from "@/lib/nativePermissionDelivery";
import { schemaFields } from "@/components/blocks/ElicitationSchemaForm";

/**
 * The answer-option labels of an AskUserQuestion-shaped `requestedSchema`, or none for any other
 * schema. Kept beside the binary check so a single-choice prompt is not mistaken for Approve/Reject.
 */
export function extractOptionLabels(schema: Record<string, unknown>, phase: string): string[] {
  const properties = schema.properties;
  if (!properties || typeof properties !== "object") return [];
  // Only when ``answer`` is the whole question. A schema pairing it with, say,
  // a required ``reason`` renders as buttons that submit the answer and drop
  // the reason the server said it needed; that shape belongs to the form.
  if (Object.keys(properties as Record<string, unknown>).length !== 1) return [];
  const answer = (properties as Record<string, unknown>).answer;
  if (!answer || typeof answer !== "object") return [];
  const required = schema.required;
  if (
    phase !== "ask_user_question" &&
    (!Array.isArray(required) || !required.includes("answer") || Object.hasOwn(answer, "default"))
  )
    return [];
  // Preserve server-supplied display labels in the schema form.
  if (Array.isArray((answer as Record<string, unknown>).enumNames)) return [];
  const enumValues = (answer as Record<string, unknown>).enum;
  if (!Array.isArray(enumValues)) return [];
  if (enumValues.some((value) => typeof value !== "string" || value.length === 0)) return [];
  return enumValues.filter((v): v is string => typeof v === "string" && v.length > 0);
}

/** Whether the prompt is a plain Approve or Reject that can be answered in place. */
export function isBinaryApprovalPrompt(elicitation: ElicitationRequest): boolean {
  if (askUserQuestionPayloadOf(elicitation) !== null) return false;
  if (exitPlanModePlan(elicitation.exitPlanMode) !== null) return false;
  const { url } = elicitation;
  if (typeof url === "string" && url.length > 0 && !url.startsWith("/approve/")) return false;
  const schema = elicitation.requestedSchema;
  return (
    extractOptionLabels(schema, elicitation.phase).length === 0 && !schemaFields(schema).length
  );
}

/** A verdict's `_meta` for a native harness names the delivery attempt it answers. */
export function withNativeDeliveryAttempt(
  nativeDelivery: NativePermissionDelivery | undefined,
  meta?: Record<string, unknown>,
): Record<string, unknown> | undefined {
  return nativeDelivery ? { ...meta, native_delivery_attempt: nativeDelivery.attempt } : meta;
}
