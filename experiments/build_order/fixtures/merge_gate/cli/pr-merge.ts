// 比較の入口。requests と receipts は記録の配列、ports は観測と合流の差し替え先。
import {
  runPrMerge,
} from "../feedback/review-merge-gate.ts";
import type { Ports } from "../feedback/run-pr-merge.ts";
import type { Receipt, Request } from "../feedback/review-merge-gate.ts";

export const merge = (ports: Ports, requests: Request[], receipts: Receipt[]) => runPrMerge(ports, requests, receipts);
