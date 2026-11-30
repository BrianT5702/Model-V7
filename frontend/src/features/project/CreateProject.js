import React, { useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { FaFile } from 'react-icons/fa';
import api from '../../api/api';
import ProjectFolderAssignStep from './ProjectFolderAssignStep';
import {
    UNCATEGORIZED_KEY,
    buildProjectPath,
    folderKeyToId,
    getFolderPath,
    getNextListOrder,
    mergeProjectFolderMeta,
} from './projectFolderUtils';

const IMPORT_PHASE_LABEL = {
    upload: 'Sending the drawing',
    read: 'Reading the wall lines',
    build: 'Building walls and joints',
    open: 'Opening the project',
};

function formatFileSize(bytes) {
    const size = Number(bytes) || 0;
    if (size < 1024) return `${size} B`;
    if (size < 1024 * 1024) return `${Math.max(1, Math.round(size / 1024))} KB`;
    return `${(size / (1024 * 1024)).toFixed(1)} MB`;
}

function nameFromDrawing(fileName) {
    return (fileName || '')
        .replace(/\.(dwg|dxf)$/i, '')
        .replace(/[_-]+/g, ' ')
        .trim();
}

function isDrawingFile(file) {
    const lowerName = (file?.name || '').toLowerCase();
    return lowerName.endsWith('.dwg') || lowerName.endsWith('.dxf');
}

const CreateProject = ({
    projects = [],
    setProjects,
    onClose,
    folders = [],
    setFolders,
    foldersAvailable = false,
    targetFolderKey = null,
    onFolderAssigned,
}) => {
    const [step, setStep] = useState('create');
    const [createdProject, setCreatedProject] = useState(null);
    const [assignFolderKey, setAssignFolderKey] = useState(UNCATEGORIZED_KEY);
    const [isAssigning, setIsAssigning] = useState(false);
    const [assignError, setAssignError] = useState('');
    const [formData, setFormData] = useState({
        name: '',
        width: '',
        length: '',
        height: '',
        wall_thickness: '',
    });
    const [dbConnectionError, setDbConnectionError] = useState(false);
    const [projectCreateError, setProjectCreateError] = useState('');
    const [isSubmitting, setIsSubmitting] = useState(false);
    const [createMode, setCreateMode] = useState('blank');
    const [importFile, setImportFile] = useState(null);
    const [importDragOver, setImportDragOver] = useState(false);
    const [importError, setImportError] = useState('');
    const [isImporting, setIsImporting] = useState(false);
    const [importFileName, setImportFileName] = useState('');
    const [importPhase, setImportPhase] = useState('upload');
    const [importElapsed, setImportElapsed] = useState(0);
    const planInputRef = useRef(null);
    const navigate = useNavigate();

    useEffect(() => {
        if (!isImporting) return undefined;
        const timer = window.setInterval(() => {
            setImportElapsed((seconds) => seconds + 1);
        }, 1000);
        return () => window.clearInterval(timer);
    }, [isImporting]);

    const targetFolderLabel = targetFolderKey != null
        ? getFolderPath(targetFolderKey, folders)
        : null;

    const handleChange = (e) => {
        setFormData({ ...formData, [e.target.name]: e.target.value });
        if (projectCreateError) {
            setProjectCreateError('');
        }
    };

    const isDatabaseConnectionError = (error) => (
        error.code === 'ERR_NETWORK' ||
        error.code === 'ECONNREFUSED' ||
        error.code === 'ENOTFOUND' ||
        error.message?.includes('Network Error') ||
        error.message?.includes('Failed to fetch') ||
        error.message?.includes('Connection refused') ||
        error.message?.includes('getaddrinfo ENOTFOUND') ||
        (error.response?.status >= 500 && error.response?.status < 600)
    );

    const showDatabaseError = () => {
        setDbConnectionError(true);
        setTimeout(() => setDbConnectionError(false), 5000);
    };

    const updateProjectInList = (project) => {
        setProjects((prevProjects) => {
            const exists = prevProjects.some((p) => p.id === project.id);
            if (exists) {
                return prevProjects.map((p) => (p.id === project.id ? { ...p, ...project } : p));
            }
            return [...prevProjects, project];
        });
    };

    const getProjectsSnapshot = (project) => (
        projects.some((p) => p.id === project.id) ? projects : [...projects, project]
    );

    const assignProjectToFolder = async (project, folderKey, projectsSnapshot = getProjectsSnapshot(project)) => {
        const targetFolderId = folderKeyToId(folderKey);
        const listOrder = getNextListOrder(projectsSnapshot, folderKey);

        const response = await api.patch(`projects/${project.id}/`, {
            folder: targetFolderId,
            list_order: listOrder,
        });

        return mergeProjectFolderMeta(response.data, folderKey, folders);
    };

    const finishWithFolder = (folderKey) => {
        onFolderAssigned?.(folderKey);
        if (onClose) onClose();
    };

    const finalizeCreatedProject = async (project) => {
        updateProjectInList(project);
        setFormData({ name: '', width: '', length: '', height: '', wall_thickness: '' });

        if (foldersAvailable && targetFolderKey != null) {
            const folderKey = targetFolderKey;
            const updated = await assignProjectToFolder(project, folderKey);
            updateProjectInList(updated);
            finishWithFolder(folderKey);
            return;
        }

        if (foldersAvailable) {
            setCreatedProject(project);
            setAssignFolderKey(UNCATEGORIZED_KEY);
            setStep('assign-folder');
            return;
        }

        finishWithFolder(UNCATEGORIZED_KEY);
    };

    const openImportedProject = async (project) => {
        updateProjectInList(project);
        let folderKey = UNCATEGORIZED_KEY;
        if (foldersAvailable && targetFolderKey != null) {
            folderKey = targetFolderKey;
            try {
                const updated = await assignProjectToFolder(project, folderKey);
                updateProjectInList(updated);
                onFolderAssigned?.(folderKey);
            } catch (error) {
                console.error('Folder assign after import failed:', error);
            }
        }
        navigate(buildProjectPath(project.id, folderKey));
    };

    const handleAssignConfirm = async () => {
        if (!createdProject) return;
        setIsAssigning(true);
        setAssignError('');

        try {
            const updated = await assignProjectToFolder(createdProject, assignFolderKey);
            updateProjectInList(updated);
            finishWithFolder(assignFolderKey);
        } catch (error) {
            if (isDatabaseConnectionError(error)) {
                showDatabaseError();
            } else {
                setAssignError('Failed to save the project to that folder. Please try again.');
            }
        } finally {
            setIsAssigning(false);
        }
    };

    const handleAssignSkip = () => {
        finishWithFolder(UNCATEGORIZED_KEY);
    };

    const handleSubmit = async (e) => {
        e.preventDefault();
        if (createMode === 'import') {
            await startImport();
            return;
        }

        const width = parseFloat(formData.width);
        const length = parseFloat(formData.length);
        const height = parseFloat(formData.height);
        const wallThickness = parseFloat(formData.wall_thickness);

        if (width <= 0 || length <= 0 || height <= 0) {
            setProjectCreateError('Width, Length, and Height must be greater than 0');
            setTimeout(() => setProjectCreateError(''), 5000);
            return;
        }

        if (wallThickness <= 0) {
            setProjectCreateError('Wall Thickness must be greater than 0');
            setTimeout(() => setProjectCreateError(''), 5000);
            return;
        }

        setIsSubmitting(true);
        setProjectCreateError('');

        try {
            const response = await api.post('projects/', formData);
            await finalizeCreatedProject(response.data);
        } catch (error) {
            console.error('Error creating project:', error);

            if (isDatabaseConnectionError(error)) {
                showDatabaseError();
            } else if (error.response?.data?.name) {
                setProjectCreateError(`Error: ${error.response.data.name[0]}`);
            } else if (error.response?.data?.error) {
                setProjectCreateError(`Error: ${error.response.data.error}`);
            } else {
                setProjectCreateError('An error occurred while creating the project. Please try again.');
            }
            setTimeout(() => setProjectCreateError(''), 5000);
        } finally {
            setIsSubmitting(false);
        }
    };

    const acceptPlanFile = (file) => {
        if (!file) return;
        if (!isDrawingFile(file)) {
            setImportError('Use a DWG or DXF file.');
            return;
        }
        setImportFile(file);
        setImportError('');
        setFormData((prev) => {
            if ((prev.name || '').trim()) return prev;
            const suggested = nameFromDrawing(file.name);
            return suggested ? { ...prev, name: suggested } : prev;
        });
    };

    const startImport = async () => {
        const file = importFile;
        if (!file) {
            setImportError('Choose a DWG or DXF file.');
            return;
        }
        if (!isDrawingFile(file)) {
            setImportError('Use a DWG or DXF file.');
            return;
        }

        const name = (formData.name || '').trim();
        if (!name) {
            setImportError('Enter a project name.');
            return;
        }

        setIsImporting(true);
        setImportPhase('upload');
        setImportElapsed(0);
        setImportFileName(file.name || 'plan');
        setImportError('');
        setProjectCreateError('');
        let opened = false;
        try {
            const body = new FormData();
            body.append('name', name);
            body.append('file', file);
            body.append('region_index', '0');
            const response = await api.post('projects/import-from-pdf/', body, {
                headers: { 'Content-Type': 'multipart/form-data' },
                timeout: 180000,
            });
            const meta = response.data?.import_meta;
            if (meta) {
                const parts = [
                    `${meta.created_count ?? 0} walls`,
                    `${meta.doors_count ?? 0} doors`,
                    `${meta.rooms_count ?? 0} rooms`,
                    `${meta.intersections_count ?? 0} joints`,
                ];
                console.info('Plan import:', meta.dialect, parts.join(', '));
            }
            setImportPhase('open');
            await openImportedProject(response.data);
            opened = true;
        } catch (error) {
            console.error('Error importing project from plan file:', error);
            if (isDatabaseConnectionError(error)) {
                showDatabaseError();
            } else if (error.code === 'ECONNABORTED' || /timeout/i.test(error.message || '')) {
                setImportError(
                    'Import timed out. Large drawings can take 1–3 minutes. Try again, or check whether the project already appeared in the list.'
                );
            } else if (error.response?.data?.name) {
                const nameErr = Array.isArray(error.response.data.name)
                    ? error.response.data.name[0]
                    : error.response.data.name;
                setImportError(String(nameErr));
            } else if (error.response?.data?.error) {
                setImportError(String(error.response.data.error));
            } else {
                setImportError('The drawing could not be imported. Try again.');
            }
        } finally {
            if (!opened) {
                setIsImporting(false);
                setImportFileName('');
                setImportPhase('upload');
                setImportElapsed(0);
            }
        }
    };

    const shownPhase = importPhase === 'open'
        ? 'open'
        : importElapsed < 4
            ? 'upload'
            : importElapsed < 20
                ? 'read'
                : 'build';
    const importProgress = shownPhase === 'open'
        ? 100
        : Math.min(88, Math.round(100 * (1 - Math.exp(-importElapsed / 28))));
    const elapsedLabel = `${Math.floor(importElapsed / 60)}:${String(importElapsed % 60).padStart(2, '0')}`;
    const phaseOrder = ['upload', 'read', 'build', 'open'];
    const shownIndex = phaseOrder.indexOf(shownPhase);

    return (
        <div className="max-w-4xl mx-auto bg-white p-8 rounded-2xl shadow-xl border border-gray-100 relative">
            {isImporting && (
                <div className="fixed inset-0 z-[20000] bg-gray-900/60 flex items-center justify-center p-6">
                    <div className="bg-white rounded-2xl shadow-2xl max-w-md w-full px-8 py-8">
                        <div className="flex items-center gap-4">
                            <div className="animate-spin rounded-full h-12 w-12 border-b-4 border-blue-600 shrink-0" />
                            <div className="min-w-0">
                                <h3 className="text-xl font-bold text-gray-900">Importing plan</h3>
                                <p className="text-sm font-medium text-gray-800 truncate">{importFileName}</p>
                            </div>
                        </div>
                        <div className="mt-6 h-2 rounded-full bg-gray-100 overflow-hidden">
                            <div
                                className="h-full bg-blue-600 transition-all duration-700"
                                style={{ width: `${importProgress}%` }}
                            />
                        </div>
                        <p className="mt-3 text-sm font-medium text-gray-900">
                            {IMPORT_PHASE_LABEL[shownPhase]}
                        </p>
                        <ol className="mt-4 space-y-2">
                            {phaseOrder.map((phase, index) => {
                                const done = index < shownIndex;
                                const current = index === shownIndex;
                                return (
                                    <li key={phase} className="flex items-center gap-2 text-sm">
                                        <span
                                            className={`flex h-5 w-5 items-center justify-center rounded-full text-xs font-semibold ${
                                                done
                                                    ? 'bg-blue-600 text-white'
                                                    : current
                                                        ? 'bg-blue-100 text-blue-700 ring-2 ring-blue-600'
                                                        : 'bg-gray-100 text-gray-400'
                                            }`}
                                        >
                                            {done ? '✓' : index + 1}
                                        </span>
                                        <span className={current ? 'text-gray-900 font-medium' : done ? 'text-gray-600' : 'text-gray-400'}>
                                            {IMPORT_PHASE_LABEL[phase]}
                                        </span>
                                    </li>
                                );
                            })}
                        </ol>
                        <p className="mt-4 text-xs text-gray-500">
                            {elapsedLabel} elapsed. Large drawings can take a minute. This stays up until the project opens.
                        </p>
                    </div>
                </div>
            )}

            {onClose && (
                <button
                    type="button"
                    onClick={onClose}
                    disabled={isImporting}
                    className="absolute top-4 right-4 p-2 text-gray-400 hover:text-gray-600 hover:bg-gray-100 rounded-full transition-colors"
                >
                    <svg className="w-6 h-6" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M6 18L18 6M6 6l12 12" />
                    </svg>
                </button>
            )}

            {dbConnectionError && (
                <div className="fixed top-4 left-1/2 transform -translate-x-1/2 z-50 bg-red-100 border border-red-400 text-red-700 px-4 py-3 rounded shadow-lg">
                    <div className="flex items-center">
                        <svg className="w-5 h-5 mr-2" fill="currentColor" viewBox="0 0 20 20">
                            <path fillRule="evenodd" d="M18 10a8 8 0 11-16 0 8 8 0 0116 0zm-7 4a1 1 0 11-2 0 1 1 0 012 0zm-1-9a1 1 0 00-1 1v4a1 1 0 102 0V6a1 1 0 00-1-1z" clipRule="evenodd" />
                        </svg>
                        <span className="font-medium">Fail to connect to database. Try again later.</span>
                    </div>
                </div>
            )}

            {projectCreateError && (
                <div className="fixed top-20 left-1/2 transform -translate-x-1/2 z-50 bg-red-100 border border-red-400 text-red-700 px-4 py-3 rounded-lg shadow-lg">
                    <div className="flex items-center">
                        <svg className="w-5 h-5 mr-2" fill="currentColor" viewBox="0 0 20 20">
                            <path fillRule="evenodd" d="M18 10a8 8 0 11-16 0 8 8 0 0116 0zm-7 4a1 1 0 11-2 0 1 1 0 012 0zm-1-9a1 1 0 00-1 1v4a1 1 0 102 0V6a1 1 0 00-1-1z" clipRule="evenodd" />
                        </svg>
                        <span className="font-medium">{projectCreateError}</span>
                    </div>
                </div>
            )}

            {step === 'assign-folder' && createdProject ? (
                <ProjectFolderAssignStep
                    projectName={createdProject.name}
                    folders={folders}
                    setFolders={setFolders}
                    selectedFolderKey={assignFolderKey}
                    onSelectedFolderKeyChange={setAssignFolderKey}
                    onConfirm={handleAssignConfirm}
                    onSkip={handleAssignSkip}
                    isSubmitting={isAssigning}
                    error={assignError}
                />
            ) : (
                <>
                    <h2 className="text-3xl font-bold text-gray-900 mb-2 text-center">Create New Project</h2>
                    {targetFolderLabel && (
                        <p className="text-center text-sm text-blue-700 bg-blue-50 border border-blue-100 rounded-lg px-3 py-2 mb-6">
                            This project will be added to <span className="font-semibold">{targetFolderLabel}</span>.
                        </p>
                    )}

                    <form onSubmit={handleSubmit} className="space-y-6">
                        <div className="grid grid-cols-2 rounded-lg bg-gray-100 p-1">
                            <button
                                type="button"
                                onClick={() => setCreateMode('blank')}
                                disabled={isImporting}
                                className={`rounded-md px-3 py-2 text-sm font-medium ${
                                    createMode === 'blank'
                                        ? 'bg-white text-gray-900 shadow-sm'
                                        : 'text-gray-600 hover:text-gray-900'
                                }`}
                            >
                                Blank project
                            </button>
                            <button
                                type="button"
                                onClick={() => setCreateMode('import')}
                                disabled={isImporting}
                                className={`rounded-md px-3 py-2 text-sm font-medium ${
                                    createMode === 'import'
                                        ? 'bg-white text-gray-900 shadow-sm'
                                        : 'text-gray-600 hover:text-gray-900'
                                }`}
                            >
                                Import drawing
                            </button>
                        </div>

                        {createMode === 'blank' ? (
                            <>
                        <div className="flex gap-6">
                            <div className="flex-1">
                                <label className="block text-sm font-medium text-gray-700">Project Name</label>
                                <input
                                    type="text"
                                    name="name"
                                    placeholder="Enter project name"
                                    value={formData.name}
                                    onChange={handleChange}
                                    required
                                    className="mt-1 block w-full rounded-md border border-gray-300 px-4 py-2 focus:ring-2 focus:ring-blue-500 focus:border-blue-500"
                                />
                            </div>
                        </div>

                        <div className="flex gap-6">
                            <div className="flex-1">
                                <label className="block text-sm font-medium text-gray-700">Width (mm)</label>
                                <input
                                    type="number"
                                    name="width"
                                    placeholder="Width"
                                    value={formData.width}
                                    onChange={handleChange}
                                    min="100"
                                    required
                                    className="mt-1 block w-full rounded-md border border-gray-300 px-4 py-2 focus:ring-2 focus:ring-blue-500 focus:border-blue-500"
                                />
                            </div>
                            <div className="flex-1">
                                <label className="block text-sm font-medium text-gray-700">Length (mm)</label>
                                <input
                                    type="number"
                                    name="length"
                                    placeholder="Length"
                                    value={formData.length}
                                    onChange={handleChange}
                                    min="100"
                                    required
                                    className="mt-1 block w-full rounded-md border border-gray-300 px-4 py-2 focus:ring-2 focus:ring-blue-500 focus:border-blue-500"
                                />
                            </div>
                            <div className="flex-1">
                                <label className="block text-sm font-medium text-gray-700">Height (mm)</label>
                                <input
                                    type="number"
                                    name="height"
                                    placeholder="Height"
                                    value={formData.height}
                                    onChange={handleChange}
                                    min="100"
                                    required
                                    className="mt-1 block w-full rounded-md border border-gray-300 px-4 py-2 focus:ring-2 focus:ring-blue-500 focus:border-blue-500"
                                />
                            </div>
                        </div>

                        <div className="flex gap-6">
                            <div className="flex-1">
                                <label className="block text-sm font-medium text-gray-700">Wall Thickness (mm)</label>
                                <input
                                    type="number"
                                    name="wall_thickness"
                                    placeholder="Wall Thickness"
                                    value={formData.wall_thickness}
                                    onChange={handleChange}
                                    min="25"
                                    className="mt-1 block w-full rounded-md border border-gray-300 px-4 py-2 focus:ring-2 focus:ring-blue-500 focus:border-blue-500"
                                />
                            </div>
                        </div>

                        <div className="flex justify-end">
                            <button
                                type="submit"
                                disabled={isSubmitting || isImporting}
                                className="px-6 py-2 bg-blue-500 text-white rounded-lg hover:bg-blue-600 transition disabled:opacity-60"
                            >
                                {isSubmitting ? 'Creating...' : 'Create Project'}
                            </button>
                        </div>
                            </>
                        ) : (
                            <div className="space-y-4">
                                <div
                                    onDragOver={(event) => {
                                        event.preventDefault();
                                        setImportDragOver(true);
                                    }}
                                    onDragLeave={() => setImportDragOver(false)}
                                    onDrop={(event) => {
                                        event.preventDefault();
                                        setImportDragOver(false);
                                        acceptPlanFile(event.dataTransfer.files?.[0]);
                                    }}
                                    className={`rounded-xl border-2 border-dashed px-4 py-5 ${
                                        importDragOver
                                            ? 'border-blue-500 bg-blue-50'
                                            : 'border-gray-300 bg-gray-50'
                                    }`}
                                >
                                    {importFile ? (
                                        <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
                                            <div className="flex items-center gap-3 min-w-0">
                                                <FaFile className="w-5 h-5 text-blue-600 shrink-0" />
                                                <div className="min-w-0">
                                                    <p className="text-sm font-medium text-gray-900 truncate">{importFile.name}</p>
                                                    <p className="text-xs text-gray-500">{formatFileSize(importFile.size)} · DWG / DXF</p>
                                                </div>
                                            </div>
                                            <div className="flex gap-2 shrink-0">
                                                <button
                                                    type="button"
                                                    onClick={() => planInputRef.current?.click()}
                                                    className="px-3 py-1.5 text-sm rounded-md border border-gray-300 bg-white text-gray-700 hover:bg-gray-100"
                                                >
                                                    Change
                                                </button>
                                                <button
                                                    type="button"
                                                    onClick={() => {
                                                        setImportFile(null);
                                                        setImportError('');
                                                    }}
                                                    className="px-3 py-1.5 text-sm rounded-md border border-gray-300 bg-white text-gray-700 hover:bg-gray-100"
                                                >
                                                    Remove
                                                </button>
                                            </div>
                                        </div>
                                    ) : (
                                        <button
                                            type="button"
                                            onClick={() => planInputRef.current?.click()}
                                            className="w-full py-6 text-center"
                                        >
                                            <FaFile className="w-6 h-6 text-blue-600 mx-auto mb-2" />
                                            <p className="text-sm font-medium text-gray-800">
                                                Drop a DWG or DXF here, or click to browse
                                            </p>
                                            <p className="text-xs text-gray-500 mt-1">
                                                Walls are read from the CAD wall layers.
                                            </p>
                                        </button>
                                    )}
                                    <input
                                        ref={planInputRef}
                                        type="file"
                                        accept=".dwg,.dxf,image/vnd.dwg,application/dxf"
                                        className="hidden"
                                        onChange={(event) => {
                                            acceptPlanFile(event.target.files?.[0]);
                                            event.target.value = '';
                                        }}
                                    />
                                </div>

                                <div>
                                    <label className="block text-sm font-medium text-gray-700">Project name</label>
                                    <input
                                        type="text"
                                        name="name"
                                        placeholder="Project name"
                                        value={formData.name}
                                        onChange={handleChange}
                                        className="mt-1 block w-full rounded-md border border-gray-300 px-4 py-2 focus:ring-2 focus:ring-blue-500 focus:border-blue-500"
                                    />
                                    <p className="mt-1 text-xs text-gray-500">
                                        The drawing sets the site size. Add rooms after the project opens.
                                    </p>
                                </div>

                                {importError && (
                                    <div className="rounded-md border border-red-200 bg-red-50 text-red-700 text-sm px-3 py-2">
                                        {importError}
                                    </div>
                                )}

                                <div className="flex justify-end">
                                    <button
                                        type="button"
                                        onClick={startImport}
                                        disabled={isImporting || isSubmitting || !importFile}
                                        className="px-6 py-2 bg-blue-500 text-white rounded-lg hover:bg-blue-600 transition disabled:opacity-60"
                                    >
                                        Import and open
                                    </button>
                                </div>
                            </div>
                        )}
                    </form>
                </>
            )}
        </div>
    );
};

export default CreateProject;
