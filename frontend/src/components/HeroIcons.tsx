export function GridFoldLogo() {
  return (
    <svg width="28" height="28" viewBox="0 0 32 32" fill="none" aria-hidden="true">
      {/* Folded document back sheet */}
      <path
        d="M11 4C11 2.89543 11.8954 2 13 2H22L28 8V22C28 23.1046 27.1046 24 26 24H13C11.8954 24 11 23.1046 11 22V4Z"
        fill="#2563EB"
      />
      <path d="M22 2V7C22 7.55228 22.4477 8 23 8H28L22 2Z" fill="#93C5FD" />
      {/* Front folded grid card */}
      <rect x="4" y="8" width="16" height="21" rx="2.5" fill="#1E293B" />
      <rect x="6.8" y="11.5" width="4.4" height="3.2" rx="0.6" fill="#FFFFFF" />
      <rect x="12.6" y="11.5" width="4.6" height="3.2" rx="0.6" fill="#BFDBFE" />
      <rect x="6.8" y="16.4" width="4.4" height="3.2" rx="0.6" fill="#BFDBFE" />
      <rect x="12.6" y="16.4" width="4.6" height="3.2" rx="0.6" fill="#FFFFFF" />
      <rect x="6.8" y="21.3" width="4.4" height="3.2" rx="0.6" fill="#FFFFFF" />
      <rect x="12.6" y="21.3" width="4.6" height="3.2" rx="0.6" fill="#60A5FA" />
    </svg>
  );
}

export function DocFileIcon() {
  return (
    <div className="hero-icon-card hero-icon-left" aria-hidden="true">
      <svg width="78" height="94" viewBox="0 0 78 94" fill="none">
        {/* Paper sheet */}
        <path
          d="M14 4C14 1.79086 15.7909 0 18 0H54L74 20V88C74 90.2091 72.2091 92 70 92H18C15.7909 92 14 90.2091 14 88V4Z"
          fill="#FFFFFF"
          stroke="#CBD5E1"
          strokeWidth="2"
        />
        {/* Folded corner */}
        <path d="M54 0V16C54 18.2091 55.7909 20 58 20H74L54 0Z" fill="#DBEAFE" />
        {/* Document text lines */}
        <rect x="30" y="28" width="32" height="5" rx="2.5" fill="#94A3B8" />
        <rect x="30" y="40" width="34" height="5" rx="2.5" fill="#CBD5E1" />
        <rect x="30" y="52" width="28" height="5" rx="2.5" fill="#CBD5E1" />
        <rect x="30" y="64" width="32" height="5" rx="2.5" fill="#CBD5E1" />
        {/* Microsoft Word-style blue badge */}
        <rect x="2" y="32" width="34" height="34" rx="6" fill="#2B579A" />
        <path
          d="M10.5 41L13.7 55.5H16.5L19 45.6L21.5 55.5H24.3L27.5 41H24.6L22.8 51.2L20.3 41H17.7L15.2 51.2L13.4 41H10.5Z"
          fill="#FFFFFF"
        />
      </svg>
      <div className="hero-icon-tag">
        <span className="tag-dot tag-dot-red" /> PDF / DOCX
      </div>
    </div>
  );
}

export function ExcelFileIcon() {
  return (
    <div className="hero-icon-card hero-icon-right" aria-hidden="true">
      <svg width="96" height="84" viewBox="0 0 96 84" fill="none">
        {/* Spreadsheet sheet */}
        <rect
          x="16"
          y="4"
          width="76"
          height="74"
          rx="7"
          fill="#FFFFFF"
          stroke="#CBD5E1"
          strokeWidth="2"
        />
        {/* Green header bar */}
        <path
          d="M16 11C16 7.13401 19.134 4 23 4H85C88.866 4 92 7.13401 92 11V20H16V11Z"
          fill="#107C41"
        />
        {/* Grid cells */}
        <rect x="24" y="28" width="18" height="9" rx="2" fill="#E2E8F0" />
        <rect x="46" y="28" width="18" height="9" rx="2" fill="#DCFCE7" />
        <rect x="68" y="28" width="16" height="9" rx="2" fill="#E2E8F0" />

        <rect x="24" y="42" width="18" height="9" rx="2" fill="#F1F5F9" />
        <rect x="46" y="42" width="18" height="9" rx="2" fill="#F1F5F9" />
        <rect x="68" y="42" width="16" height="9" rx="2" fill="#DCFCE7" />

        <rect x="24" y="56" width="18" height="9" rx="2" fill="#E2E8F0" />
        <rect x="46" y="56" width="18" height="9" rx="2" fill="#E2E8F0" />
        <rect x="68" y="56" width="16" height="9" rx="2" fill="#F1F5F9" />

        {/* Microsoft Excel-style green badge */}
        <rect x="2" y="24" width="34" height="34" rx="6" fill="#107C41" />
        <path
          d="M12.2 33.5L17.1 41L11.8 48.5H15.3L19 43L22.7 48.5H26.2L20.9 41L25.8 33.5H22.4L19 38.9L15.6 33.5H12.2Z"
          fill="#FFFFFF"
        />
      </svg>
      <div className="hero-icon-tag">
        <span className="tag-dot tag-dot-green" /> .xlsx
      </div>
    </div>
  );
}
