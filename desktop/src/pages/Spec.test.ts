import { describe, expect, it } from "vitest";
import { buildMatrixCsv, filterByProfile, profileChipLabel } from "./Spec";
import type { ComplianceResult } from "../core/specApi";

const row = (id: string, cam: string, status: string, extra: object = {}) =>
  ({ profile_name: "P", requirement_id: id, requirement: "x", camera_model: cam, status, evidence: "", ...extra });

describe("buildMatrixCsv", () => {
  it("writes BOM, semicolons, CRLF, quoting and Turkish text", () => {
    const result = {
      requirements: [{ id: "R1", category: "Optik", requirement: "x" }],
      matrix: [
        row("R1", "Kamera A", "Uyumlu", { requirement: 'Yüz; "tanıma"\nşart', evidence_kind: "optik motor", standard_clause: "EN 62676-4 §6" }),
        row("R1", "Kamera B", "Kısmi", { user_status: "Uyumsuz" }),
      ],
    } as unknown as ComplianceResult;
    const csv = buildMatrixCsv(result);
    expect(csv.startsWith("﻿")).toBe(true);
    expect(csv.endsWith("\r\n")).toBe(true);
    expect(csv.slice(1)).toBe(
      "Madde;İster;Kategori;Kanıt türü;Standart maddesi;Kamera A;Kamera B\r\n" +
      'R1;"Yüz; ""tanıma""\nşart";Optik;optik motor;EN 62676-4 §6;Uyumlu;Uyumsuz\r\n',
    );
  });
});

describe("profile selector helpers", () => {
  const prof = (id: string, name: string, extra: object = {}) => ({ id, name, description: "", ...extra });
  const result = {
    profiles: [prof("P1", "ITEM 1 - Termal", { expected_type: "thermal", quantity: 555 }), prof("P2", "ITEM 2 - PTZ", { expected_type: "ptz" })],
    requirements: [{ id: "P1-R1", profile_id: "P1" }, { id: "P2-R1", profile_id: "P2" }, { id: "P2-R2", profile_id: "P2" }],
    matrix: [row("P1-R1", "A", "Uyumlu", { profile_id: "P1" }), row("P2-R1", "B", "Kısmi", { profile_id: "P2" })],
    camera_scores: [{ profile_id: "P2", profile_name: "x", camera_model: "B", score: 60, verdict: "Kısmi", notes: "" },
      { profile_id: "P1", profile_name: "y", camera_model: "A", score: 90, verdict: "Uyumlu", notes: "" }],
  } as unknown as ComplianceResult;

  it("builds 'name · quantity · type' chip labels and leaves out what is unknown", () => {
    expect(profileChipLabel(result.profiles[0])).toBe("ITEM 1 - Termal · 555 adet · Termal");
    expect(profileChipLabel(result.profiles[1])).toBe("ITEM 2 - PTZ · PTZ");
    expect(profileChipLabel(prof("P3", "Genel"))).toBe("Genel");
  });

  it("keeps the whole result for 'Tümü' and narrows matrix, requirements and scores for one profile", () => {
    expect(filterByProfile(result, "")).toBe(result);
    const p2 = filterByProfile(result, "P2");
    expect(p2.requirements.map((r) => r.id)).toEqual(["P2-R1", "P2-R2"]);
    expect(p2.matrix.map((r) => r.requirement_id)).toEqual(["P2-R1"]);
    expect(p2.camera_scores.map((s) => s.camera_model)).toEqual(["B"]);
  });

  it("falls back to the profile name for results without profile ids (older analyses)", () => {
    const old = { ...result, matrix: [row("R1", "A", "Uyumlu", { profile_name: "ITEM 1 - Termal" })], requirements: [], camera_scores: [] } as unknown as ComplianceResult;
    expect(filterByProfile(old, "P1").matrix).toHaveLength(1);
    expect(filterByProfile(old, "P2").matrix).toHaveLength(0);
  });
});
