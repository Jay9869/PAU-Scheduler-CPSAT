import React, { useState } from 'react';
import Header from './Header';
import FileUpload from './FileUpload';
import TimetableResults from './TimetableResults';
import InstructionsModal from './InstructionsModal';
import { uploadFile, generateTimetable, downloadTimetable, loadSession, attachInput } from '../services/api';
import './TimetableGenerator.css';

// Bold + highlight every 'quoted value' in a validation message so the cell to fix stands out
// (the quotes are kept on purpose: they reveal stray spaces or odd characters inside the value).
const highlightData = (text) =>
  String(text || '').split(/('[^']*')/g).map((part, i) =>
    /^'[^']*'$/.test(part) ? (
      <strong key={i} style={{ backgroundColor: '#ffe69c', color: '#3d2e00', padding: '0 4px', borderRadius: '3px' }}>
        {part}
      </strong>
    ) : (
      <React.Fragment key={i}>{part}</React.Fragment>
    )
  );

const TimetableGenerator = () => {
  const [selectedFile, setSelectedFile] = useState(null);
  const [uploadId, setUploadId] = useState(null); // Track upload ID for downloads
  const [isProcessing, setIsProcessing] = useState(false);
  const [progress, setProgress] = useState(0);
  const [progressText, setProgressText] = useState('');
  const [generatedData, setGeneratedData] = useState([]);
  const [showInstructions, setShowInstructions] = useState(false);
  const [error, setError] = useState('');
  const [inputValidation, setInputValidation] = useState(null); // warnings found in the uploaded template
  const [solverWarning, setSolverWarning] = useState(null); // {level, message} when the optimiser fell back or failed

  const [generations, setGenerations] = useState('');
  const [session, setSession] = useState(null); // set when a saved JSON / Excel timetable was reopened

  const handleFileSelect = (file) => {
    console.log('File selected:', file);
    setSelectedFile(file);
    setError('');
    setInputValidation(null);
    setGeneratedData([]);
    setUploadId(null); // Reset upload ID
    setSession(null);
    setGenerations('');
    // Generations selector intentionally not auto-shown (disabled)
  };

  const handleFileReset = () => {
    console.log('Resetting file selection');
    setSelectedFile(null);
    setUploadId(null);
    setIsProcessing(false);
    setProgress(0);
    setProgressText('');
    setGeneratedData([]);
    setError('');
    setInputValidation(null);
    setSolverWarning(null);
    setGenerations('');
    setSession(null);
  };

  const showSession = (data, openedFrom, extra = {}) => {
    setSession({
      name: data.source_file,
      openedFrom,
      fromExcel: !!data.from_excel,
      hasInput: !!data.has_input,
      hasLecturers: !!data.has_lecturers,
      manualCells: data.manual_cells || [],
      groupIdx: data.ui?.currentGroupIdx || 0,
      ...extra,
    });
    setUploadId(data.upload_id);
    setGeneratedData(data.timetables);
  };

  // An older Excel timetable has no input data inside it: take the spreadsheet once, then show violations.
  const handleAttachInput = async ({ file, timetables, manualCells, groupIdx }) => {
    setError('');
    try {
      const data = await attachInput({ uploadId, file, timetables, manualCells });
      showSession(data, session.openedFrom, { openViolations: true, groupIdx });
    } catch (err) {
      setError(err.message || 'Could not use this spreadsheet');
      window.alert(err.message || 'Could not use this spreadsheet');
    }
  };

  const handleReopen = async (file) => {
    if (isProcessing) return;
    if (generatedData.length > 0 && !window.confirm(
      'Replace the timetable on screen? Use "Save Progress" first if you want to keep your changes.')) return;

    setIsProcessing(true);
    setError('');
    setProgress(30);
    setProgressText(`Opening ${file.name}...`);
    try {
      const data = await loadSession(file);
      // Restore what the user had ignored before the timetable is drawn.
      try {
        const ui = data.ui || {};
        window.localStorage.setItem(`ignoredConstraints:${data.upload_id}`, JSON.stringify(ui.ignoredConstraints || []));
        window.localStorage.setItem(`ignoredViolationItems:${data.upload_id}`, JSON.stringify(ui.ignoredItemKeys || []));
      } catch (e) { /* storage unavailable: nothing is ignored */ }
      setSelectedFile(null);
      setInputValidation(null);
      setSolverWarning(null);
      showSession(data, file.name);
    } catch (err) {
      setError(err.message || 'Could not open this file');
    } finally {
      setIsProcessing(false);
      setProgress(0);
      setProgressText('');
    }
  };

  const startGeneration = async (currentUploadId) => {
    // Start generation with progress updates and user-provided generations
    setProgress(30);
    setProgressText('Starting timetable generation...');

    const progressCallback = (progressData) => {
      console.log('Progress update:', progressData);
      if (!progressData) return;
      const pct = typeof progressData.percentage === 'number' ? progressData.percentage : null;
      if (pct !== null) {
        // Allow progress to reach 100 when backend reports completion
        const clampedProgress = Math.min(Math.max(pct, 30), 100);
        setProgress(clampedProgress);
      }
      if (progressData.message) {
        setProgressText(progressData.message);
      }
    };

    // Build options: require generations
    const gens = parseInt(generations, 10);
    const options = Number.isFinite(gens) && gens > 0 ? { max_generations: gens } : {};

    // Generate timetable using the upload ID with options
    console.log('Generating timetable with ID:', currentUploadId, 'options:', options);
    const timetableData = await generateTimetable(currentUploadId, progressCallback, options);
    console.log('Timetable generation completed:', timetableData);

    // Extract timetables from response - handle different response formats
    // PRIORITIZE timetables_raw which contains the actual grid data (rows),
    // whereas 'timetables' usually contains just the summary cards.
    let timetables = [];
    if (timetableData) {
      timetables =
        timetableData.timetables_raw ||
        timetableData.data?.timetables_raw ||
        timetableData.timetables ||
        timetableData.data?.timetables ||
        timetableData.results ||
        (Array.isArray(timetableData) ? timetableData : []);
    }

    console.log('Extracted timetables:', timetables);

    if (!Array.isArray(timetables)) {
      console.warn('Timetables is not an array, converting:', timetables);
      timetables = timetables ? [timetables] : [];
    }

    const solverReport = timetableData && timetableData.solver_report;
    if (solverReport && solverReport.degraded) {
      setSolverWarning({ level: 'error', message: solverReport.message || 'The optimiser could not finish, so this timetable has many violations.' });
    } else if (solverReport && solverReport.late_relaxed && solverReport.message) {
      setSolverWarning({ level: 'warning', message: solverReport.message });
    } else {
      setSolverWarning(null);
    }

    setProgress(100);
    setProgressText('Complete!');
    setGeneratedData(timetables);

    setTimeout(() => {
      setIsProcessing(false);
      setProgress(0);
      setProgressText('');
    }, 1500);
  };

  const handleGenerate = async () => {
    if (!selectedFile || isProcessing) {
      console.log('Cannot generate: no file selected or already processing');
      return;
    }

    // Generations selector is disabled; use backend defaults unless user supplies options

    if (!uploadId) {
      // Perform upload first, then immediately start generation
      console.log('Starting upload then generation...');
      setIsProcessing(true);
      setError('');
      setGeneratedData([]);
      setSession(null);
      setProgress(5);
      setProgressText('Preparing upload...');

      try {
        setProgress(10);
        setProgressText('Uploading file...');
        console.log('Uploading file:', selectedFile.name);

        const uploadResponse = await uploadFile(selectedFile);
        console.log('Upload response:', uploadResponse);

        const currentUploadId =
          uploadResponse?.uploadId ||
          uploadResponse?.upload_id ||
          uploadResponse?.fileId ||
          uploadResponse?.id ||
          (uploadResponse?.meta && (
            uploadResponse.meta.upload_id ||
            uploadResponse.meta.uploadId ||
            uploadResponse.meta.id
          ));

        console.log('Extracted upload ID:', currentUploadId);

        if (!currentUploadId) {
          throw new Error('Upload ID not returned by server. Response: ' + JSON.stringify(uploadResponse));
        }

        setUploadId(currentUploadId);
        setInputValidation(uploadResponse?.meta?.validation || null);
        await startGeneration(currentUploadId);
        return;
      } catch (err) {
        console.error('Timetable generation error:', err);
        let errorMessage = 'An error occurred while generating the timetable';
        if (err?.response?.data?.error) {
          errorMessage = err.response.data.error;
        } else if (err?.response?.data?.message) {
          errorMessage = err.response.data.message;
        } else if (err?.message) {
          errorMessage = err.message;
        }
        setError(errorMessage);
        setIsProcessing(false);
        setProgress(0);
        setProgressText('');
        setUploadId(null);
        return;
      }
    }

    try {
      setIsProcessing(true);
      await startGeneration(uploadId);
    } catch (err) {
      console.error('Timetable generation error:', err);
      let errorMessage = 'An error occurred while generating the timetable';
      if (err?.response?.data?.error) {
        errorMessage = err.response.data.error;
      } else if (err?.response?.data?.message) {
        errorMessage = err.response.data.message;
      } else if (err?.message) {
        errorMessage = err.message;
      }
      setError(errorMessage);
      setIsProcessing(false);
      setProgress(0);
      setProgressText('');
      setUploadId(null);
    }
  };

  const handleDownload = async (format) => {
    if (!uploadId) {
      setError('No timetable data available for download - missing upload ID');
      return;
    }

    if (generatedData.length === 0) {
      setError('No timetable data available for download - no generated data');
      return;
    }

    console.log(`Starting download: ${format} format for upload ID: ${uploadId}`);

    try {
      await downloadTimetable(uploadId, format);
      console.log('Download completed successfully');
    } catch (err) {
      console.error('Download error:', err);
      let errorMessage = 'An error occurred while downloading';
      if (err?.response?.data?.error) {
        errorMessage = err.response.data.error;
      } else if (err?.response?.data?.message) {
        errorMessage = err.response.data.message;
      } else if (err?.message) {
        errorMessage = err.message;
      }
      setError(errorMessage);
    }
  };

  console.log('Rendering TimetableGenerator component', handleDownload);

  // Debug log for component state
  console.log('TimetableGenerator state:', {
    selectedFile: selectedFile?.name,
    uploadId,
    isProcessing,
    progress,
    generatedDataLength: generatedData.length,
    error
  });

  return (
    <div className="timetable-generator">
      <Header
        onShowInstructions={() => setShowInstructions(true)}
      />

      <main className="main-container">
        <FileUpload
          selectedFile={selectedFile}
          onFileSelect={handleFileSelect}
          onFileReset={handleFileReset}
          onGenerate={handleGenerate}
          isProcessing={isProcessing}
          progress={progress}
          progressText={progressText}
          error={error}
          disableGenerate={isProcessing}
          showGenerationsSelector={false}
          generations={generations}
          onGenerationsChange={(val) => setGenerations(val)}
          onLoadProgress={handleReopen}
          onUpdateExcel={handleReopen}
        />

        {session && !isProcessing && (
          <div className="session-note" style={{
            color: '#11214D', backgroundColor: '#deeafe', border: '1px solid #25418e',
            borderRadius: '4px', padding: '12px', marginTop: '16px', fontSize: '14px'
          }}>
            <strong>Opened:</strong> {session.openedFrom}
            {session.fromExcel && (
              <div style={{ marginTop: '6px' }}>
                You can move classes and change rooms, then download the updated Excel file. Only the groups in
                this file are checked, so clashes with groups outside it are not detected.
                {!session.hasInput && ' This file was downloaded before input data was stored in it: click View Violations and choose the input spreadsheet it was made from.'}
              </div>
            )}
          </div>
        )}

        {uploadId && !isProcessing && generatedData.length > 0 && (
          <>
            <TimetableResults
              key={uploadId}
              result={{ timetables: generatedData }}
              uploadId={uploadId}
              session={session}
              onAttachInput={handleAttachInput}
            />
          </>
        )}

        {solverWarning && (
          <div className="solver-warning" style={{
            color: solverWarning.level === 'error' ? '#842029' : '#664d03',
            backgroundColor: solverWarning.level === 'error' ? '#f8d7da' : '#fff3cd',
            border: solverWarning.level === 'error' ? '1px solid #f5c2c7' : '1px solid #ffecb5',
            borderRadius: '4px',
            padding: '12px',
            marginTop: '16px',
            fontSize: '14px'
          }}>
            <strong>{solverWarning.level === 'error' ? 'This timetable was NOT optimised.' : 'Fallback timetable.'}</strong> {solverWarning.message}
          </div>
        )}

        {inputValidation && inputValidation.grouped && inputValidation.grouped.some((g) => g.severity !== 'info') && (
          <div className="input-warnings" style={{
            color: '#664d03',
            backgroundColor: '#fff3cd',
            border: '1px solid #ffecb5',
            borderRadius: '4px',
            padding: '12px',
            marginTop: '16px',
            fontSize: '14px'
          }}>
            <strong>
              Your Excel file was accepted, but {inputValidation.summary.warnings} thing(s) look wrong or risky.
            </strong>{' '}
            The timetable is being generated anyway; fixing these and uploading again gives a more reliable result.
            {inputValidation.grouped.filter((g) => g.severity !== 'info').map((g) => (
              <details key={g.code} style={{ marginTop: '8px' }}>
                <summary style={{ cursor: 'pointer' }}>
                  <strong>{g.title}</strong> ({g.count})
                </summary>
                <ul style={{ margin: '6px 0 0 18px' }}>
                  {g.items.slice(0, 15).map((it, idx) => (
                    <li key={idx} style={{ marginBottom: '4px' }}>
                      {it.sheet ? (
                        <strong style={{ color: '#3d2e00' }}>{`[${it.sheet}${it.row ? ' row ' + it.row : ''}]`}</strong>
                      ) : null}{' '}
                      {highlightData(it.message)}
                      {it.fix ? <em> {'\u2192'} {highlightData(it.fix)}</em> : null}
                    </li>
                  ))}
                  {g.items.length > 15 && <li>... and {g.items.length - 15} more</li>}
                </ul>
              </details>
            ))}
          </div>
        )}

        {error && (
          <div className="error-message" style={{ 
            whiteSpace: 'pre-wrap',
            color: '#dc3545', 
            backgroundColor: '#f8d7da',
            border: '1px solid #f5c6cb',
            borderRadius: '4px',
            padding: '12px',
            marginTop: '16px',
            fontSize: '14px'
          }}>
            <strong>Error:</strong> {error}
          </div>
        )}
      </main>

      <InstructionsModal
        isOpen={showInstructions}
        onClose={() => setShowInstructions(false)}
      />
    </div>
  );
};

export default TimetableGenerator;