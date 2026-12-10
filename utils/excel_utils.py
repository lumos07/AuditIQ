"""
Utilidades para generación de archivos Excel de facturas.
"""

from typing import Dict, Any
from datetime import datetime
from io import BytesIO
import logging

from openpyxl import Workbook
from openpyxl.styles import Font, Alignment, PatternFill, Border, Side
from openpyxl.utils import get_column_letter

logger = logging.getLogger("excel_utils")


def generar_excel_factura(datos: Dict[str, Any], filename: str = None) -> BytesIO:
    """
    Generates an Excel file with the invoice data.
    
    Args:
        datos: Dictionary with invoice data (frontend format)
        filename: Name of the original PDF file (optional)
    
    Returns:
        BytesIO: Buffer with the generated Excel file
    """
    try:
        # Create workbook
        wb = Workbook()
        ws = wb.active
        ws.title = "Invoice"
        
        # === ESTILOS ===
        titulo_font = Font(name='Arial', size=14, bold=True, color="FFFFFF")
        titulo_fill = PatternFill(start_color="4472C4", end_color="4472C4", fill_type="solid")
        
        header_font = Font(name='Arial', size=11, bold=True, color="FFFFFF")
        header_fill = PatternFill(start_color="5B9BD5", end_color="5B9BD5", fill_type="solid")
        
        label_font = Font(name='Arial', size=10, bold=True)
        normal_font = Font(name='Arial', size=10)
        
        total_font = Font(name='Arial', size=11, bold=True)
        total_fill = PatternFill(start_color="E7E6E6", end_color="E7E6E6", fill_type="solid")
        
        border = Border(
            left=Side(style='thin'),
            right=Side(style='thin'),
            top=Side(style='thin'),
            bottom=Side(style='thin')
        )
        
        center_alignment = Alignment(horizontal='center', vertical='center')
        left_alignment = Alignment(horizontal='left', vertical='center')
        right_alignment = Alignment(horizontal='right', vertical='center')
        
        # === TÍTULO PRINCIPAL ===
        row = 1
        ws.merge_cells(f'A{row}:F{row}')
        cell = ws[f'A{row}']
        cell.value = "INVOICE - EXTRACTED DATA"
        cell.font = titulo_font
        cell.fill = titulo_fill
        cell.alignment = center_alignment
        ws.row_dimensions[row].height = 25
        
        row += 1
        
        # === DOCUMENT INFO ===
        if filename:
            ws[f'A{row}'] = "Source File:"
            ws[f'A{row}'].font = label_font
            ws[f'B{row}'] = filename
            ws[f'B{row}'].font = normal_font
            row += 1
        
        ws[f'A{row}'] = "Generation Date:"
        ws[f'A{row}'].font = label_font
        ws[f'B{row}'] = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
        ws[f'B{row}'].font = normal_font
        row += 2
        
        # === CUSTOMER DATA ===
        ws.merge_cells(f'A{row}:F{row}')
        cell = ws[f'A{row}']
        cell.value = "CUSTOMER DATA"
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = center_alignment
        row += 1
        
        # Customer Code (if exists)
        ws[f'A{row}'] = "Customer Code:"
        ws[f'A{row}'].font = label_font
        ws[f'B{row}'] = datos.get('codigo_cliente') or 'N/A'
        ws[f'B{row}'].font = normal_font
        row += 1
        
        # Company Name / Customer Name
        ws[f'A{row}'] = "Customer Name:"
        ws[f'A{row}'].font = label_font
        ws.merge_cells(f'B{row}:F{row}')
        ws[f'B{row}'] = datos.get('customer_name') or 'N/A'
        ws[f'B{row}'].font = normal_font
        row += 1
        
        # Address
        ws[f'A{row}'] = "Address:"
        ws[f'A{row}'].font = label_font
        ws.merge_cells(f'B{row}:F{row}')
        ws[f'B{row}'] = datos.get('customer_address') or 'N/A'
        ws[f'B{row}'].font = normal_font
        row += 1
        
        # District / State / Place of Supply
        ws[f'A{row}'] = "Place of Supply:"
        ws[f'A{row}'].font = label_font
        ws[f'B{row}'] = datos.get('place_of_supply') or 'N/A'
        ws[f'B{row}'].font = normal_font
        row += 1
        for label, field in (("Buyer GSTIN:", "gstin"), ("Seller GSTIN:", "seller_gstin")):
            ws.cell(row, 1, label).font = label_font
            ws.cell(row, 2, datos.get(field)).font = normal_font
            row += 1
        row += 1
        
        # === ITEMS (TABLE) ===
        ws.merge_cells(f'A{row}:F{row}')
        cell = ws[f'A{row}']
        cell.value = "ITEM DETAILS"
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = center_alignment
        row += 1
        
        # Encabezados de tabla
        headers = ['#', 'Description', 'Quantity', 'Unit Price', 'Subtotal', 'HSN', 'Discount', 'GST %', 'GST Amount']
        for col_num, header in enumerate(headers, 1):
            cell = ws.cell(row=row, column=col_num)
            cell.value = header
            cell.font = Font(name='Arial', size=10, bold=True)
            cell.fill = PatternFill(start_color="D9E1F2", end_color="D9E1F2", fill_type="solid")
            cell.alignment = center_alignment
            cell.border = border
        
        row += 1
        
        # Items
        items = datos.get('items', [])
        if items:
            for idx, item in enumerate(items, 1):
                ws.cell(row=row, column=1, value=idx).alignment = center_alignment
                ws.cell(row=row, column=1).border = border
                
                ws.cell(row=row, column=2, value=item.get('description', 'N/A')).alignment = left_alignment
                ws.cell(row=row, column=2).border = border
                
                ws.cell(row=row, column=3, value=item.get('quantity', 0)).alignment = center_alignment
                ws.cell(row=row, column=3).border = border
                
                precio = item.get('unit_price', 0)
                ws.cell(row=row, column=4, value=precio).alignment = right_alignment
                ws.cell(row=row, column=4).number_format = '#,##0.00'
                ws.cell(row=row, column=4).border = border
                
                subtotal = item.get('subtotal', 0)
                ws.cell(row=row, column=5, value=subtotal).alignment = right_alignment
                ws.cell(row=row, column=5).number_format = '#,##0.00'
                ws.cell(row=row, column=5).border = border
                for column, field in enumerate(('hsn', 'discount', 'tax_rate', 'gst_amount'), start=6):
                    ws.cell(row=row, column=column, value=item.get(field)).border = border
                
                row += 1
        else:
            ws.merge_cells(f'A{row}:E{row}')
            ws[f'A{row}'] = "No items registered"
            ws[f'A{row}'].alignment = center_alignment
            ws[f'A{row}'].font = Font(italic=True)
            row += 1
        
        row += 1
        
        # === TOTALS ===
        moneda = datos.get('currency', 'INR')
        
        # Subtotal
        ws[f'D{row}'] = "Subtotal:"
        ws[f'D{row}'].font = label_font
        ws[f'D{row}'].alignment = right_alignment
        ws[f'E{row}'] = datos.get('subtotal', 0)
        ws[f'E{row}'].font = normal_font
        ws[f'E{row}'].number_format = f'"{moneda}" #,##0.00'
        ws[f'E{row}'].alignment = right_alignment
        row += 1
        
        # IGV/GST (Using Total Tax or CGST+SGST if needed, but we have multiple taxes now)
        # For simplicity, we just put total CGST/SGST/IGST
        ws[f'D{row}'] = "CGST:"
        ws[f'D{row}'].font = label_font
        ws[f'D{row}'].alignment = right_alignment
        ws[f'E{row}'] = datos.get('cgst', 0)
        ws[f'E{row}'].font = normal_font
        ws[f'E{row}'].number_format = f'"{moneda}" #,##0.00'
        ws[f'E{row}'].alignment = right_alignment
        row += 1
        
        ws[f'D{row}'] = "SGST:"
        ws[f'D{row}'].font = label_font
        ws[f'D{row}'].alignment = right_alignment
        ws[f'E{row}'] = datos.get('sgst', 0)
        ws[f'E{row}'].font = normal_font
        ws[f'E{row}'].number_format = f'"{moneda}" #,##0.00'
        ws[f'E{row}'].alignment = right_alignment
        row += 1
        
        ws[f'D{row}'] = "IGST:"
        ws[f'D{row}'].font = label_font
        ws[f'D{row}'].alignment = right_alignment
        ws[f'E{row}'] = datos.get('igst', 0)
        ws[f'E{row}'].font = normal_font
        ws[f'E{row}'].number_format = f'"{moneda}" #,##0.00'
        ws[f'E{row}'].alignment = right_alignment
        row += 1
        
        for label, field in (
            ("Invoice Discount:", "discount"), ("Taxable Charges:", "charges"),
            ("Cess:", "cess"), ("Rounding Adjustment:", "rounding"),
        ):
            if datos.get(field) is not None:
                ws.cell(row, 4, label).font = label_font
                ws.cell(row, 5, datos[field]).number_format = f'"{moneda}" #,##0.00'
                row += 1

        # Total
        ws[f'D{row}'] = "TOTAL:"
        ws[f'D{row}'].font = total_font
        ws[f'D{row}'].fill = total_fill
        ws[f'D{row}'].alignment = right_alignment
        ws[f'D{row}'].border = border
        
        ws[f'E{row}'] = datos.get('total', 0)
        ws[f'E{row}'].font = total_font
        ws[f'E{row}'].fill = total_fill
        ws[f'E{row}'].number_format = f'"{moneda}" #,##0.00'
        ws[f'E{row}'].alignment = right_alignment
        ws[f'E{row}'].border = border
        row += 2
        
        # === DETRACCIÓN (si existe) ===
        detraccion = datos.get('detraccion')
        if detraccion and ((detraccion.get('porcentaje') or 0) > 0 or (detraccion.get('monto') or 0) > 0):
            ws.merge_cells(f'A{row}:F{row}')
            cell = ws[f'A{row}']
            cell.value = "DETRACCIÓN"
            cell.font = header_font
            cell.fill = header_fill
            cell.alignment = center_alignment
            row += 1
            
            # Porcentaje
            ws[f'D{row}'] = "Porcentaje:"
            ws[f'D{row}'].font = label_font
            ws[f'D{row}'].alignment = right_alignment
            ws[f'E{row}'] = f"{detraccion.get('porcentaje', 0)}%"
            ws[f'E{row}'].font = normal_font
            ws[f'E{row}'].alignment = right_alignment
            row += 1
            
            # Monto
            ws[f'D{row}'] = "Monto Detracción:"
            ws[f'D{row}'].font = label_font
            ws[f'D{row}'].alignment = right_alignment
            ws[f'E{row}'] = detraccion.get('monto', 0)
            ws[f'E{row}'].font = normal_font
            ws[f'E{row}'].number_format = f'"{moneda}" #,##0.00'
            ws[f'E{row}'].alignment = right_alignment
            row += 1
        
        row += 2
        
        # === ADDITIONAL INFO ===
        ws[f'A{row}'] = "Payment Method:"
        ws[f'A{row}'].font = label_font
        ws[f'B{row}'] = datos.get('payment_method') or 'N/A'
        ws[f'B{row}'].font = normal_font
        row += 1
        
        ws[f'A{row}'] = "Currency:"
        ws[f'A{row}'].font = label_font
        ws[f'B{row}'] = moneda
        ws[f'B{row}'].font = normal_font
        
        # === AJUSTAR ANCHOS DE COLUMNA ===
        ws.column_dimensions['A'].width = 20
        ws.column_dimensions['B'].width = 40
        ws.column_dimensions['C'].width = 12
        ws.column_dimensions['D'].width = 18
        ws.column_dimensions['E'].width = 15
        ws.column_dimensions['F'].width = 15
        
        validation = datos.get("validation")
        if validation:
            audit = wb.create_sheet("Validation")
            audit.append(["Status", validation["status"]])
            audit.append(["Severity", "Check", "Item", "Details"])
            for finding in datos.get("anomalies", []):
                index = finding.get("item_index")
                audit.append([
                    finding["severity"], finding["type"],
                    index + 1 if index is not None else None, finding["message"],
                ])
            audit.column_dimensions["A"].width = 18
            audit.column_dimensions["B"].width = 32
            audit.column_dimensions["D"].width = 95

        # Invoice values are data. No generated cell requires a formula.
        for sheet in wb:
            for cells in sheet.iter_rows():
                for cell in cells:
                    if cell.data_type == "f":
                        cell.data_type = "s"

        # === GUARDAR EN BUFFER ===
        buffer = BytesIO()
        wb.save(buffer)
        buffer.seek(0)
        
        logger.info(f"Excel generated successfully for invoice")
        return buffer
    
    except Exception as e:
        logger.error(f"Error generating Excel: {e}")
        raise
