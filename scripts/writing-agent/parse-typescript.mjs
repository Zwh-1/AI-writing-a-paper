import fs from 'node:fs';
import path from 'node:path';
import {createRequire} from 'node:module';
const require=createRequire(new URL('../../frontend/package.json',import.meta.url));
let ts;
try{ts=require('typescript');}catch{ts=require('../.runtime/writing-agent/typescript/lib/typescript.js');}
const request=JSON.parse(fs.readFileSync(0,'utf8'));
const output={parser:'typescript-syntax.'+ts.version,files:[]};
const normalized=value=>path.posix.normalize('/'+value.replaceAll('\\','/')).replace(/^\/+/, '');
const known=new Set([...(request.paths??[]),...request.files.map(file=>file.path)].map(normalized));
const contents=new Map([...(request.configs??[]),...request.files].map(file=>[normalized(file.path),file.text]));
const directories=new Set(['']);
for(const file of known){let parent=path.posix.dirname(file);while(parent!=='.'&&parent!==''){directories.add(parent);parent=path.posix.dirname(parent);}}
const optionsCache=new Map();
const defaultOptions={allowJs:true,moduleResolution:ts.ModuleResolutionKind.Bundler,module:ts.ModuleKind.ESNext};
const resolutionCaches=new WeakMap();
function compilerOptions(file){
  let directory=path.posix.dirname(normalized(file));
  let config;
  while(true){
    const candidate=normalized(path.posix.join(directory,'tsconfig.json'));
    if(contents.has(candidate)){config=candidate;break;}
    if(directory==='.'||directory==='')break;
    directory=path.posix.dirname(directory);
  }
  if(!config)return defaultOptions;
  if(optionsCache.has(config))return optionsCache.get(config);
  function readConfiguration(name,seen=new Set()){
    if(seen.has(name)||seen.size>=10)return {};
    seen.add(name);
    const parsed=ts.parseConfigFileTextToJson('/'+name,contents.get(name)??'{}').config??{};
    let inherited={};
    if(typeof parsed.extends==='string'&&parsed.extends.startsWith('.')){
      let parent=normalized(path.posix.join(path.posix.dirname(name),parsed.extends));
      if(!parent.endsWith('.json'))parent+='.json';
      if(contents.has(parent))inherited=readConfiguration(parent,seen);
    }
    const own={...(parsed.compilerOptions??{})};
    if(typeof own.baseUrl==='string')own.baseUrl='/'+normalized(path.posix.join(path.posix.dirname(name),own.baseUrl));
    else if(own.paths&&!inherited.baseUrl)own.baseUrl='/'+normalized(path.posix.dirname(name));
    return {...inherited,...own};
  }
  const value=ts.convertCompilerOptionsFromJson(readConfiguration(config),'/'+path.posix.dirname(config)).options;
  const result={allowJs:true,moduleResolution:ts.ModuleResolutionKind.Bundler,module:ts.ModuleKind.ESNext,...value};
  optionsCache.set(config,result);return result;
}
const host={
  fileExists:file=>known.has(normalized(file))||contents.has(normalized(file)),
  readFile:file=>contents.get(normalized(file)),
  directoryExists:directory=>directories.has(normalized(directory).replace(/\/$/,'')),
  realpath:file=>'/'+normalized(file),getCurrentDirectory:()=> '/',useCaseSensitiveFileNames:()=>true,
};
function resolveTarget(target,file){
  const options=compilerOptions(file.path);
  let cache=resolutionCaches.get(options);
  if(!cache){cache=ts.createModuleResolutionCache('/',value=>value,options);resolutionCaches.set(options,cache);}
  return ts.resolveModuleName(target,'/'+normalized(file.path),options,host,cache).resolvedModule;
}
for(const file of request.files){
  const kind=file.path.endsWith('.tsx')?ts.ScriptKind.TSX:file.path.endsWith('.jsx')?ts.ScriptKind.JSX:/\.(?:mjs|cjs|js)$/.test(file.path)?ts.ScriptKind.JS:ts.ScriptKind.TS;
  const source=ts.createSourceFile(file.path,file.text,ts.ScriptTarget.Latest,true,kind);
  const definitions=[],imports=[],calls=[];
  const line=node=>source.getLineAndCharacterOfPosition(node.getStart(source)).line+1;
  function walk(node){
    const name=node.name?.getText(source);
    if(name && (ts.isFunctionDeclaration(node)||ts.isClassDeclaration(node)||ts.isInterfaceDeclaration(node)||ts.isMethodDeclaration(node)||ts.isVariableDeclaration(node))){
      definitions.push({symbol:name,kind:ts.isClassDeclaration(node)?'class':ts.isInterfaceDeclaration(node)?'interface':ts.isVariableDeclaration(node)?'variable':'function',start:line(node),end:source.getLineAndCharacterOfPosition(node.end).line+1});
    }
    if(ts.isImportDeclaration(node)&&ts.isStringLiteral(node.moduleSpecifier)){
      const bindings=[];const clause=node.importClause;
      if(clause?.name)bindings.push({local:clause.name.text,imported:'default'});
      if(clause?.namedBindings&&ts.isNamedImports(clause.namedBindings))for(const spec of clause.namedBindings.elements)bindings.push({local:spec.name.text,imported:(spec.propertyName??spec.name).text});
      const resolved=resolveTarget(node.moduleSpecifier.text,file);
      imports.push({target:node.moduleSpecifier.text,start:line(node),bindings,
        resolved_path:resolved&&known.has(normalized(resolved.resolvedFileName))?normalized(resolved.resolvedFileName):null});
    }
    if(ts.isExportDeclaration(node)&&node.moduleSpecifier&&ts.isStringLiteral(node.moduleSpecifier)){
      const resolved=resolveTarget(node.moduleSpecifier.text,file);
      imports.push({target:node.moduleSpecifier.text,start:line(node),bindings:[],reexport:true,
        resolved_path:resolved&&known.has(normalized(resolved.resolvedFileName))?normalized(resolved.resolvedFileName):null});
    }
    if(ts.isCallExpression(node)){
      const target=node.expression.getText(source);
      if(target.length<160)calls.push({target,start:line(node)});
      if(ts.isPropertyAccessExpression(node.expression)&&['get','post','put','patch','delete','use'].includes(node.expression.name.text)&&node.arguments.length&&ts.isStringLiteral(node.arguments[0]))definitions.push({symbol:node.expression.name.text+' '+node.arguments[0].text,kind:'literal_route',start:line(node),end:source.getLineAndCharacterOfPosition(node.end).line+1});
    }
    ts.forEachChild(node,walk);
  }
  walk(source);
  output.files.push({path:file.path,parser:output.parser,definitions:definitions.slice(0,5000),imports:imports.slice(0,2000),calls:calls.slice(0,10000),truncated:definitions.length>5000||imports.length>2000||calls.length>10000,
    original_counts:{definitions:definitions.length,imports:imports.length,calls:calls.length},
    diagnostics:source.parseDiagnostics.map(x=>({start:x.start,message:ts.flattenDiagnosticMessageText(x.messageText,' ')}))});
}
process.stdout.write(JSON.stringify(output));
