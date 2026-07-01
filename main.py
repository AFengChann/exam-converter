import os
import re
from fastapi import FastAPI, UploadFile, File
from fastapi.responses import FileResponse, HTMLResponse
import pdfplumber
from PIL import Image
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.platypus import BaseDocTemplate, PageTemplate, Frame, Paragraph, Spacer, Table as RLTable, \
    Image as RLImage
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont

app = FastAPI()

try:
    pdfmetrics.registerFont(TTFont('SimSun', './fonts/simsun.ttc'))
    pdfmetrics.registerFont(TTFont('SimHei', './fonts/simhei.ttf'))
except Exception as e:
    print(f"字体加载失败，请检查fonts文件夹: {e}")


# --- 核心算法：页面元素抓取与排序 ---
def process_pdf_page(page, page_idx, upload_dir):
    """
    精细化解析单页：将文本、表格、图形按从上到下的 y 坐标组合成一个有序流
    """
    elements = []

    # 1. 提取并记录所有表格的边界
    tables = page.find_tables()
    table_bboxes = [t.bbox for t in tables]

    for t in tables:
        # t.bbox = (x0, y0, x1, y1)
        elements.append({
            'type': 'table',
            'top': t.bbox[1],
            'data': t.extract()
        })

    # 2. 提取并记录所有的矢量图形（针对行测几何图）
    # 如果页面有大量的 draw 对象（lines/rects）且不在表格范围内，判定为几何图形
    if len(page.rects) + len(page.lines) > 10:
        # 寻找图形的聚集区间，这里简化处理：将非表格非文本的绘图活跃区截图
        # 实际全卷如 "2027国考行测模考大赛（第二十三季）.pdf" 中的几何题，我们可以切出其 bbox
        # 稳妥起见，若有图形，我们对图形所在的大致区域进行裁剪
        draw_y = [r['top'] for r in page.rects if 'top' in r] + [l['top'] for l in page.lines if 'top' in l]
        if draw_y and not tables:  # 举例：如果没有表格但有大量线条，说明是纯图形
            y0, y1 = min(draw_y) - 5, max(draw_y) + 5
            # 将该区域导出为图片
            try:
                img = page.to_image(resolution=150)
                crop_path = os.path.join(upload_dir, f"crop_{page_idx}.png")
                # 转换为 PIL 截取对应高度
                img.original.crop((0, y0 * 2, page.width * 2, y1 * 2)).save(crop_path)  # 乘2对应分辨率缩放
                elements.append({
                    'type': 'image',
                    'top': y0,
                    'path': crop_path,
                    'width': page.width - 80,
                    'height': y1 - y0
                })
            except Exception as e:
                print(f"图形裁剪失败: {e}")

    # 3. 提取文本行（过滤掉属于表格内部的文本，防止重复）
    text_objects = page.extract_words()

    # 将分散的单词按照行（top坐标相似）聚合成行文本
    lines_dict = {}
    for word in text_objects:
        # 过滤掉落在表格内部的文字
        in_table = False
        for bbox in table_bboxes:
            if bbox[0] <= word['x0'] <= bbox[2] and bbox[1] <= word['top'] <= bbox[3]:
                in_table = True
                break
        if in_table:
            continue

        # 智能拟合行：y坐标相差在3个点以内的视为同一行
        found = False
        for top_key in lines_dict.keys():
            if abs(word['top'] - top_key) < 3:
                lines_dict[top_key].append(word)
                found = True
                break
        if not found:
            lines_dict[word['top']] = [word]

    # 构建清洗后的文本行
    for top_key, words in lines_dict.items():
        # 按 x0 排序拼接成整行
        words.sort(key=lambda x: x['x0'])
        line_text = "".join([w['text'] for w in words])

        # 过滤原机构的水印/页眉页脚干扰词
        if any(k in line_text for k in ["粉笔", "扫描二维码", "听课刷题", "共26页"]):
            continue
        if re.match(r'^第\s*\d+\s*页', line_text):
            continue

        elements.append({
            'type': 'text',
            'top': top_key,
            'text': line_text
        })

    # 4. 关键：将所有元素按照在页面中出现的纵向先后顺序（top）进行重排
    elements.sort(key=lambda x: x['top'])
    return elements


# --- PDF 标准双栏重新编译引擎 ---
def build_national_exam_pdf(all_pages_elements, output_path):
    doc = BaseDocTemplate(output_path, pagesize=A4)
    margin = 40
    gutter = 20
    frame_width = (595.27 - (margin * 2) - gutter) / 2
    frame_height = 841.89 - (margin * 2) - 40

    frame_left = Frame(margin, margin + 30, frame_width, frame_height, id='col1', leftPadding=0, rightPadding=0,
                       topPadding=0, bottomPadding=0)
    frame_right = Frame(margin + frame_width + gutter, margin + 30, frame_width, frame_height, id='col2', leftPadding=0,
                        rightPadding=0, topPadding=0, bottomPadding=0)

    def draw_decorations(canvas, doc):
        canvas.saveState()
        page_num = canvas.getPageNumber()
        canvas.setFont('SimSun', 10)
        canvas.drawCentredString(595.27 / 2, 30, f"第 {page_num} 页")
        if page_num == 1:
            canvas.setFont('SimHei', 11)
            canvas.drawString(margin, 805, "绝密★启用前")
            canvas.line(margin, 800, 595.27 - margin, 800)
        canvas.restoreState()

    template = PageTemplate(id='dual', frames=[frame_left, frame_right], onPage=draw_decorations)
    doc.addPageTemplates([template])

    styles = getSampleStyleSheet()
    title_style = ParagraphStyle('T', fontName='SimHei', fontSize=15, leading=22, alignment=1, spaceAfter=12)
    section_style = ParagraphStyle('S', fontName='SimHei', fontSize=11, leading=16, spaceBefore=10, spaceAfter=6)
    body_style = ParagraphStyle('B', fontName='SimSun', fontSize=9.5, leading=14, spaceAfter=4)
    table_cell_style = ParagraphStyle('TC', fontName='SimSun', fontSize=8.5, leading=11)

    story = []
    story.append(Paragraph("中央机关及其直属机构公务员录用考试", title_style))
    story.append(Paragraph("行政职业能力测验模拟试卷", title_style))
    story.append(Spacer(1, 15))

    for page_elements in all_pages_elements:
        for item in page_elements:
            if item['type'] == 'text':
                text = item['text']
                # 判定大题题干
                if re.match(r'^[一二三四五六七\.、\s]+(政治理论|常识判断|言语理解|数量关系|判断推理|资料分析)', text):
                    story.append(Paragraph(text, section_style))
                else:
                    story.append(Paragraph(text, body_style))

            elif item['type'] == 'table':
                # 将重新提取的机构结构化表格，转化为 ReportLab 标准表格对象
                table_data = []
                for row in item['data']:
                    formatted_row = [Paragraph(str(cell or ''), table_cell_style) for cell in row]
                    table_data.append(formatted_row)
                if table_data:
                    # 限制表格总宽度不超过分栏宽度
                    rl_table = RLTable(table_data, colWidths=[frame_width / len(table_data[0])] * len(table_data[0]))
                    rl_table.setStyle([
                        ('BACKGROUND', (0, 0), (-1, 0), '#f2f2f2'),
                        ('GRID', (0, 0), (-1, -1), 0.5, '#777777'),
                        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
                        ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
                        ('TOPPADDING', (0, 0), (-1, -1), 4),
                    ])
                    story.append(Spacer(1, 4))
                    story.append(rl_table)
                    story.append(Spacer(1, 4))

            elif item['type'] == 'image':
                # 插入拦截裁剪下来的几何图形
                try:
                    story.append(Spacer(1, 4))
                    # 等比例缩放图片以适应分栏宽度
                    scale = frame_width / item['width']
                    img_flowable = RLImage(item['path'], width=frame_width, height=item['height'] * scale)
                    story.append(img_flowable)
                    story.append(Spacer(1, 4))
                except Exception as e:
                    print(f"图表渲染失败: {e}")

    doc.build(story)


# --- FastAPI 路由声明 ---
@app.post("/convert")
async def convert_pdf(file: UploadFile = File(...)):
    upload_dir = "temp_files"
    os.makedirs(upload_dir, exist_ok=True)

    input_path = os.path.join(upload_dir, file.filename)
    output_path = os.path.join(upload_dir, f"converted_{file.filename}")

    with open(input_path, "wb") as f:
        f.write(await file.read())

    # 执行全布局解析
    all_pages_elements = []
    with pdfplumber.open(input_path) as pdf:
        for idx, page in enumerate(pdf.pages):
            page_elements = process_pdf_page(page, idx, upload_dir)
            all_pages_elements.append(page_elements)

    # 重新编译生成标准真题PDF
    build_national_exam_pdf(all_pages_elements, output_path)

    return FileResponse(output_path, media_type='application/pdf', filename="国考真题格式排版试卷.pdf")


@app.get("/", response_class=HTMLResponse)
async def main_page():
    # 极简的前端 HTML 网页，提供拖拽上传与一键转换
    return """
    <!DOCTYPE html>
    <html>
    <head>
        <title>行测模考一键转国考真题格式</title>
        <style>
            body { font-family: sans-serif; max-width: 600px; margin: 50px auto; text-align: center; background: #f9f9f9;}
            .upload-box { border: 3px dashed #ccc; padding: 40px; background: white; border-radius: 8px; cursor: pointer;}
            button { background: #007bff; color: white; border: none; padding: 12px 24px; font-size: 16px; border-radius: 4px; margin-top: 20px; cursor: pointer;}
            button:hover { background: #0056b3; }
            #status { margin-top: 15px; color: #666; }
        </style>
    </head>
    <body>
        <h2>行测机构模拟卷 ➔ 国考真题规范排版系统</h2>
        <p>支持自动重构表格、裁剪几何图形、规范双栏及宋体字号</p>
        <div class="upload-box" onclick="document.getElementById('fileInput').click()">
            <p>点击此处选择 或 将机构PDF文件拖拽到这里</p>
            <input type="file" id="fileInput" accept=".pdf" style="display:none">
        </div>
        <button onclick="uploadFile()">开始高还原度转换</button>
        <div id="status"></div>

        <script>
            async function uploadFile() {
                const fileInput = document.getElementById('fileInput');
                if (fileInput.files.length === 0) { alert('请先选择一个PDF文件！'); return; }

                const formData = new FormData();
                formData.append('file', fileInput.files[0]);

                const statusDiv = document.getElementById('status');
                statusDiv.innerText = "正在深度解析全卷图形、表格并重构排版，请稍候...";

                try {
                    const response = await fetch('/convert', { method: 'POST', body: formData });
                    if (!response.ok) throw new Error('转换失败');

                    const blob = await response.blob();
                    const url = window.URL.createObjectURL(blob);
                    const a = document.createElement('a');
                    a.href = url;
                    a.download = "标准国考规范格式试卷.pdf";
                    document.body.appendChild(a);
                    a.click();
                    a.remove();
                    statusDiv.innerText = "转换成功！标准双栏PDF已开始下载。";
                </script>
    </body>
    </html>
    """