/**
 * Windows command-line assembly, ported line-for-line from
 * append_quoted_arg/build_command_line in the retired workbench_job.node
 * addon (job_object.c). Unlike the C version, arguments are never truncated:
 * the addon read each argument into a 32768-byte stack buffer and silently
 * cut longer values.
 */

type QuotedArgParts = string[];

function appendQuotedArg(parts: QuotedArgParts, arg: string, first: boolean): void {
  // The C addon quotes empty arguments and any argument containing a space,
  // tab, newline, vertical tab, or double quote. A carriage return alone does
  // not trigger quoting; keep that quirk for byte-identical command lines.
  let quote = arg.length === 0;
  if (!quote) {
    for (const character of arg) {
      if (character === " " || character === "\t" || character === "\n" || character === "\v" || character === '"') {
        quote = true;
        break;
      }
    }
  }
  if (!first) parts.push(" ");
  if (!quote) {
    parts.push(arg);
    return;
  }
  parts.push('"');
  let cursor = 0;
  for (;;) {
    let backslashes = 0;
    while (cursor < arg.length && arg[cursor] === "\\") {
      cursor += 1;
      backslashes += 1;
    }
    if (cursor >= arg.length) {
      // Trailing backslashes must survive the closing quote, so they double.
      parts.push("\\".repeat(backslashes * 2));
      break;
    }
    if (arg[cursor] === '"') {
      parts.push("\\".repeat(backslashes * 2 + 1));
      parts.push('"');
    } else {
      parts.push("\\".repeat(backslashes));
      parts.push(arg[cursor]);
    }
    cursor += 1;
  }
  parts.push('"');
}

/** Builds the quoted argv-style command line CreateProcessW expects. */
export function buildCommandLine(executable: string, args: unknown): string {
  if (!Array.isArray(args)) {
    throw new Error("arguments must be an array");
  }
  const parts: QuotedArgParts = [];
  appendQuotedArg(parts, executable, true);
  for (const item of args) {
    if (typeof item !== "string") {
      throw new Error("argument is not a string");
    }
    appendQuotedArg(parts, item, false);
  }
  return parts.join("");
}
