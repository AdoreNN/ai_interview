import type { Content, TDocumentDefinitions } from "pdfmake/interfaces";
import type { InterviewResponse, InterviewSession } from "./types";

export async function downloadInterviewReport(session: InterviewSession, interview: InterviewResponse) {
  const feedback = interview.final_feedback;
  if (!feedback) throw new Error("Результаты интервью недоступны");

  const analyst = feedback.analyst;
  const scores = Object.entries(feedback.skill_averages ?? {});
  const average = analyst?.stats.overall_score ?? (scores.length
    ? scores.reduce((sum, [, score]) => sum + score, 0) / scores.length
    : null);
  const date = new Date(session.created_at).toLocaleDateString("ru-RU");
  const content: Content[] = [
    { text: "grillo", fontSize: 13, bold: true, color: "#45611d", margin: [0, 0, 0, 12] },
    { text: "Результаты интервью", style: "title" },
    { text: session.target_position, fontSize: 16, bold: true },
    { text: `${session.experience_level.toUpperCase()}  ·  ${date}`, color: "#58616c", margin: [0, 4, 0, 20] },
    { text: `Общая оценка: ${average === null ? "нет оценки" : `${average.toFixed(1)} / 10`}`, style: "score" },
  ];

  if (analyst?.stats.overall_band_label) {
    content.push({ text: analyst.stats.overall_band_label, color: "#58616c" });
  }
  if (analyst?.feedback.summary) {
    content.push({ text: "Заключение аналитика", style: "heading" }, { text: analyst.feedback.summary });
  } else {
    content.push({ text: "Подробный разбор аналитика недоступен.", color: "#58616c" });
  }
  if (scores.length) {
    content.push({ text: "Оценки по темам", style: "heading" }, {
      layout: "lightHorizontalLines",
      table: {
        headerRows: 1,
        widths: ["*", 65],
        body: [
          [{ text: "Компетенция", bold: true }, { text: "Баллы / 10", bold: true, alignment: "right" }],
          ...scores.map(([skill, score]) => [skill.replaceAll("_", " "), { text: score.toFixed(1), alignment: "right" as const }]),
        ],
      },
    });
  }

  const sections: [string, string[]][] = [
    ["Сильные стороны", analyst?.feedback.strengths ?? []],
    ["Точки роста", analyst?.feedback.weaknesses ?? feedback.weaknesses ?? []],
    ["Рекомендации", analyst?.feedback.recommendations ?? []],
  ];
  for (const [heading, items] of sections) {
    if (items.length) {
      content.push({ text: heading, style: "heading" }, { ul: items.map(text => ({ text, margin: [0, 0, 0, 4] })) });
    }
  }

  const document: TDocumentDefinitions = {
    pageSize: "A4",
    pageMargins: [44, 44, 44, 44],
    info: { title: `Результаты интервью — ${session.target_position}`, author: "Grillo" },
    defaultStyle: { font: "Roboto", fontSize: 11, color: "#20262e", lineHeight: 1.15 },
    styles: {
      title: { fontSize: 25, bold: true, margin: [0, 0, 0, 10] },
      score: { fontSize: 18, bold: true, color: "#45611d", margin: [0, 0, 0, 6] },
      heading: { fontSize: 14, bold: true, margin: [0, 17, 0, 7] },
    },
    content,
    footer: (page, total) => ({ text: `${page} / ${total}`, alignment: "right", color: "#58616c", margin: [0, 10, 44, 0], fontSize: 9 }),
  };

  const position = session.target_position.replace(/[<>:"/\\|?*\x00-\x1f]/g, "_").trim().replace(/[. ]+$/g, "");
  const filename = `${date.split(".").reverse().join("-")}_${position.slice(0, 100) || "Интервью"}.pdf`;
  const [{ default: pdfMake }, { default: fonts }] = await Promise.all([
    import("pdfmake/build/pdfmake"),
    import("pdfmake/build/vfs_fonts"),
  ]);
  // The bundled font module exports the virtual filesystem directly.
  const vfs = fonts as unknown as Record<string, string>;
  await new Promise<void>(resolve => pdfMake.createPdf(document, undefined, undefined, vfs).download(filename, resolve));
}
